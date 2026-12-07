"""Write a browsable local result and a manifest for the Electron app."""

import html
import json
from pathlib import Path
from string import Template


PAGE = Template("""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>T3S 逐球结果</title>
<style>
  :root { color-scheme: dark; font: 16px system-ui, sans-serif; background: #101416; color: #eef2ef; }
  body { margin: 0 auto; padding: 32px 24px; max-width: 1120px; }
  h1 { font-size: 28px; margin: 0 0 8px; }
  p { color: #aab6b5; overflow-wrap: anywhere; }
  a, button { color: #c3f47a; }
  .layout { display: grid; grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr); gap: 24px; align-items: start; }
  .player { position: sticky; top: 24px; }
  video { width: 100%; aspect-ratio: 16 / 9; background: #070909; border-radius: 10px; display: block; }
  .list { background: #171e20; border: 1px solid #2d383a; border-radius: 10px; overflow: auto; }
  .filters { display: flex; flex-wrap: wrap; align-items: center; gap: 10px 16px; padding: 12px; }
  .filter { display: inline-flex; gap: 6px; align-items: center; white-space: nowrap; }
  input { width: 4em; border: 1px solid #455457; border-radius: 5px; padding: 5px; font: inherit; }
  #matches { color: #aab6b5; font-size: 13px; }
  table { width: 100%; border-collapse: collapse; text-align: left; font-variant-numeric: tabular-nums; }
  th, td { padding: 10px 12px; white-space: nowrap; border-bottom: 1px solid #2d383a; }
  th { color: #aab6b5; }
  .scorer-red { color: #ffb5b2; }
  .scorer-blue { color: #b6ccff; }
  .scorer-unknown { color: #aab6b5; }
  tr:has(button[aria-current="true"]) { background: #26342c; }
  button { border: 0; background: transparent; cursor: pointer; font: inherit; padding: 4px 0; }
  @media (max-width: 750px) { .layout { grid-template-columns: 1fr; } .player { position: static; } }
</style>
</head>
<body>
<header><h1>T3S 逐球结果</h1><p>$source · $count 球 · <a href="points.csv">下载切点表</a></p></header>
<main class="layout">
  <section class="player" aria-label="视频预览">
    <video controls preload="metadata" src="$first"></video>
    <p id="selected">$first_label</p>
  </section>
  <section class="list" aria-label="回合列表">
    <div class="filters">
      <div class="filter"><span>时长 (秒)</span><input id="duration-min" aria-label="最短时长" type="number" min="0" step="any" placeholder="不限"><span>至</span><input id="duration-max" aria-label="最长时长" type="number" min="0" step="any" placeholder="不限"></div>
      <div class="filter"><span>板数</span><input id="hits-min" aria-label="最少板数" type="number" min="0" step="1" placeholder="不限"><span>至</span><input id="hits-max" aria-label="最多板数" type="number" min="0" step="1" placeholder="不限"></div>
      <button type="button" id="clear">清除筛选</button><span id="matches" role="status"></span>
    </div>
    <table>
      <thead><tr><th>片段</th><th>原片起点</th><th>时长</th><th title="按音轨估算，发球计一板">板数</th><th>得分方</th><th>文件</th></tr></thead>
      <tbody>$rows</tbody>
    </table>
  </section>
</main>
<script>
  const video = document.querySelector('video');
  const selected = document.querySelector('#selected');
  const rows = [...document.querySelectorAll('tbody tr')];
  const inputs = [...document.querySelectorAll('.filters input')];
  const range = (value, min, max) => min === '' && max === ''
    || value !== '' && (min === '' || Number(value) >= Number(min))
      && (max === '' || Number(value) <= Number(max));
  function filterRows() {
    const [minDuration, maxDuration, minHits, maxHits] = inputs.map(input => input.value);
    for (const row of rows) {
      row.hidden = !range(row.dataset.seconds, minDuration, maxDuration)
        || !range(row.dataset.hits, minHits, maxHits);
    }
    document.querySelector('#matches').textContent = rows.filter(row => !row.hidden).length + ' / ' + rows.length + ' 球';
  }
  inputs.forEach(input => input.addEventListener('input', filterRows));
  document.querySelector('#clear').addEventListener('click', () => {
    inputs.forEach(input => { input.value = ''; });
    filterRows();
  });
  filterRows();
  document.querySelector('tbody').addEventListener('click', (event) => {
    const button = event.target.closest('button[data-clip]');
    if (!button) return;
    document.querySelector('[aria-current="true"]')?.removeAttribute('aria-current');
    button.setAttribute('aria-current', 'true');
    video.src = button.dataset.clip;
    selected.textContent = [button.textContent, button.dataset.duration, button.dataset.hitsLabel, button.dataset.scorer].join(' · ');
    video.play().catch(() => {});
  });
</script>
</body>
</html>
""")

SIDES = {"red": "红方", "blue": "蓝方"}
INFERRED_FROM = {
    "game_end_inferred": "计分牌在局末清零，根据清零前比分和胜分规则推断。",
    "serve_change_inferred": "比分个位被画面边缘截断，根据发球指示变化推断。",
}


def timestamp(seconds: float) -> str:
    minutes, rest = divmod(round(seconds * 10), 600)
    return f"{minutes:02d}:{rest / 10:04.1f}"


def hit_label(hit_count: int | None) -> str:
    return f"{hit_count} 板" if hit_count is not None else "板数未知"


def scorer_label(point: dict, include_action: bool = False) -> str:
    side = SIDES.get(point.get("winner"))
    if side is None:
        return "未判定"
    action = "得分" if include_action else ""
    suffix = "（推断）" if point.get("boundary") in INFERRED_FROM else ""
    return f"{side}{action}{suffix}"


def write_report(destination: Path, source: str, rows: list[tuple], columns: tuple[str, ...]) -> None:
    results = [dict(zip(columns, row)) for row in rows]
    (destination / "points.json").write_text(
        json.dumps({"source": source, "points": results}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    write_html_report(destination, source, results)


def write_html_report(destination: Path, source: str, results: list[dict]) -> None:
    table_rows = []
    for index, result in enumerate(results, 1):
        label = f"第 {result['game']} 局 · 第 {result['point']} 球"
        duration_value = float(result["duration_sec"])
        duration = f"{duration_value:.2f} 秒"
        hits = result.get("racket_hits")
        hit_value = "" if hits is None else hits
        clip = html.escape(result["clip"], quote=True)
        current = ' aria-current="true"' if index == 1 else ""
        winner = result.get("winner")
        scorer_style = f"scorer-{winner}" if winner in SIDES else "scorer-unknown"
        reason = INFERRED_FROM.get(result.get("boundary"), "计分牌显示该方加分。") if winner in SIDES else ""
        scorer_title = f' title="{reason}"' if reason else ""
        table_rows.append(
            f'<tr data-seconds="{duration_value:.2f}" data-hits="{hit_value}">'
            f'<td><button type="button" data-clip="{clip}" data-duration="{duration}"'
            f' data-hits-label="{hit_label(hits)}" data-scorer="{scorer_label(result, True)}"{current}>'
            f'{label}</button></td><td>{timestamp(float(result["start_sec"]))}</td>'
            f'<td>{duration}</td><td>{hit_value if hits is not None else "—"}</td>'
            f'<td class="{scorer_style}"{scorer_title}>{scorer_label(result)}</td>'
            f'<td><a href="{clip}" download aria-label="下载{label}">下载</a></td></tr>'
        )
    first = results[0]
    first_label = (f"第 {first['game']} 局 · 第 {first['point']} 球 · "
                   f"{float(first['duration_sec']):.2f} 秒 · {hit_label(first.get('racket_hits'))} · "
                   f"{scorer_label(first, True)}")
    (destination / "index.html").write_text(
        PAGE.substitute(source=html.escape(source), count=len(results),
                        first=html.escape(first["clip"], quote=True), first_label=first_label,
                        rows="\n".join(table_rows)),
        encoding="utf-8",
    )
