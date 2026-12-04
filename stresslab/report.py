"""Triage report (Markdown + HTML) straight from the analytics views."""
from __future__ import annotations

import base64
import html
import io

from .store import Store

SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600"]


def _table(rows: list[dict], cols: list[str]) -> tuple[str, str]:
    if not rows:
        return "_none_\n", "<p class=mut>none</p>"
    md = "| " + " | ".join(cols) + " |\n|" + "---|" * len(cols) + "\n"
    ht = "<table><tr>" + "".join(f"<th>{html.escape(c)}</th>" for c in cols) + "</tr>"
    for r in rows:
        vals = []
        for c in cols:
            v = r.get(c)
            if isinstance(v, list):
                v = ", ".join(str(x) for x in v)
            elif hasattr(v, "strftime"):
                v = v.strftime("%Y-%m-%d %H:%M:%S")
            vals.append("" if v is None else str(v))
        md += "| " + " | ".join(x.replace("|", "/") for x in vals) + " |\n"
        hl = ["verdict", "coverage"]
        ht += "<tr>" + "".join(
            f"<td class='{'flag' if c in hl and v in ('REGRESSION', 'INTERMITTENT HANG', 'NOT COVERED', 'FAILING', 'hard failure') else ''}'>"
            f"{html.escape(v)}</td>" for c, v in zip(cols, vals)) + "</tr>"
    return md, ht + "</table>"


def rolling_chart(store: Store) -> str | None:
    rows = store.query("""
        SELECT workload, driver_version, seq,
               avg((status IN ('FAIL','HANG','CRASH'))::int) OVER
                   (PARTITION BY workload, driver_version ORDER BY started_at, seq
                    ROWS BETWEEN 9 PRECEDING AND CURRENT ROW) AS rolling10,
               status
        FROM iterations WHERE platform = 'linux-vm' AND status <> 'SKIPPED'
        ORDER BY workload, driver_version, started_at, seq""")
    if not rows:
        return None
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    series: dict[str, list] = {}
    for r in rows:
        series.setdefault(f"{r['workload']} driver {r['driver_version']}", []).append(r)
    fig, ax = plt.subplots(figsize=(8.2, 2.8))
    for i, (name, rs) in enumerate(series.items()):
        xs = [r["seq"] for r in rs]
        ys = [float(r["rolling10"]) * 100 for r in rs]
        ax.plot(xs, ys, color=SERIES[i % 4], linewidth=2, label=name)
        fails = [(r["seq"], float(r["rolling10"]) * 100) for r in rs if r["status"] != "PASS"]
        if fails:
            ax.scatter(*zip(*fails), color=SERIES[i % 4], s=36, zorder=3, edgecolor="white", linewidth=1.5)
        ax.annotate(name.split("driver ")[1], (xs[-1], ys[-1]), xytext=(6, 0), textcoords="offset points",
                    va="center", fontsize=8)
    ax.set_ylabel("failure rate, last 10 iterations (%)", color="#666", fontsize=8)
    ax.set_xlabel("iteration", color="#666", fontsize=8)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    ax.grid(color="#e6e6e6", linewidth=0.6)
    ax.legend(frameon=False, fontsize=8, loc="upper left")
    ax.set_title("Rolling failure rate of the PCIe stress series (dots: failing iterations)",
                 loc="left", fontsize=10)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=130, bbox_inches="tight")
    plt.close(fig)
    return base64.b64encode(buf.getvalue()).decode()


SECTIONS = [
    ("Driver-version regression (Wilson 95 % intervals)",
     "SELECT * FROM v_regression ORDER BY workload, platform, runs DESC",
     ["workload", "platform", "driver_version", "runs", "failures", "fail_rate", "ci_lo", "ci_hi",
      "prev_version", "verdict"]),
    ("Series behaviour (intermittency)",
     "SELECT * FROM v_series ORDER BY verdict DESC, workload",
     ["workload", "platform", "driver_version", "runs", "failures", "hangs", "fail_rate", "flips",
      "longest_fail_streak", "mean_iters_between_failures", "worst_rolling10", "verdict"]),
    ("Failure signatures",
     "SELECT * FROM v_signatures ORDER BY rank LIMIT 20",
     ["rank", "signature", "rule", "category", "iterations", "events", "workloads", "driver_versions"]),
    ("Crash recovery",
     "SELECT * FROM v_recovery ORDER BY workload",
     ["workload", "platform", "driver_version", "failures", "recovered", "not_recovered"]),
    ("Coverage",
     "SELECT * FROM v_coverage ORDER BY category, workload, platform, driver_version",
     ["category", "workload", "platform", "driver_version", "executed", "passed", "failed", "skipped",
      "coverage"]),
]


def write(store: Store, md_path, html_path) -> None:
    md = ["# Stress campaign triage\n"]
    ht = ["<!doctype html><html><head><meta charset=utf-8><meta name=viewport content='width=device-width,"
          "initial-scale=1'><title>Stress triage</title><style>body{font:14px/1.5 -apple-system,Segoe UI,"
          "Roboto,sans-serif;max-width:1100px;margin:0 auto;padding:20px 16px;color:#191919}"
          "table{border-collapse:collapse;width:100%;font-size:13px;margin-bottom:18px}"
          "th,td{border-bottom:1px solid #eee;padding:5px 8px;text-align:left;vertical-align:top}"
          "th{color:#666;font-size:12px}td.flag{color:#b42324;font-weight:600}.mut{color:#666}"
          "img{max-width:100%;border:1px solid #e6e6e6;border-radius:6px}</style></head><body>"
          "<h1>Stress campaign triage</h1>"]
    total = store.query("SELECT count(*) AS n, count(*) FILTER (WHERE status <> 'PASS' AND status <> 'SKIPPED') "
                        "AS bad FROM iterations")[0]
    md.append(f"{total['n']} iterations, {total['bad']} failing.\n")
    ht.append(f"<p class=mut>{total['n']} iterations, {total['bad']} failing.</p>")
    chart = rolling_chart(store)
    if chart:
        ht.append(f"<img alt='rolling failure rate' src='data:image/png;base64,{chart}'>")
    for title, sql, cols in SECTIONS:
        m, h = _table(store.query(sql), cols)
        md.append(f"\n## {title}\n\n{m}")
        ht.append(f"<h2>{html.escape(title)}</h2>{h}")
    ht.append("</body></html>")
    open(md_path, "w").write("\n".join(md))
    open(html_path, "w").write("".join(ht))
