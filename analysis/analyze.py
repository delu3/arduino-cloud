"""Excel/CSV から記述統計と同順位補正付き Spearman 相関を計算する。"""
import argparse
import csv
import json
import math
from pathlib import Path
import statistics
from openpyxl import load_workbook

ENVIRONMENT = ("temperature", "humidity", "light")
RATINGS = ("comfort", "thermal", "brightness")
RANGES = {"temperature": (-40, 80), "humidity": (0, 100), "light": (0, 1023),
          "comfort": (1, 5), "thermal": (1, 5), "brightness": (1, 5)}


def read_rows(path):
    if path.suffix.lower() == ".xlsx":
        book = load_workbook(path, read_only=True, data_only=True)
        try:
            sheet = book["環境データ"] if "環境データ" in book.sheetnames else book.worksheets[0]
            values = iter(sheet.values)
            header = next(values, ())
            return [dict(zip(header, row)) for row in values]
        finally:
            book.close()
    if path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as handle:
            return list(csv.DictReader(handle))
    raise ValueError(".xlsx または .csv を指定してください。")


def numeric(value, field):
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    low, high = RANGES[field]
    if not math.isfinite(value) or not low <= value <= high:
        return None
    if field in RATINGS + ("light",) and value != int(value):
        return None
    return value


def ranks(values):
    order = sorted(range(len(values)), key=values.__getitem__)
    result = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i + 1
        while j < len(order) and values[order[j]] == values[order[i]]:
            j += 1
        for k in range(i, j):
            result[order[k]] = (i + 1 + j) / 2
        i = j
    return result


def spearman(pairs):
    if len(pairs) < 3:
        return None, "insufficient_pairs"
    x, y = ranks([p[0] for p in pairs]), ranks([p[1] for p in pairs])
    if len(set(x)) < 2 or len(set(y)) < 2:
        return None, "constant_values"
    return statistics.correlation(x, y), "descriptive_only"


def analyze(rows):
    headers = set().union(*(r.keys() for r in rows)) if rows else set()
    if rows and (not set(ENVIRONMENT).issubset(headers) or not ({"comfort", "sensory"} & headers)):
        raise ValueError("必要な列: temperature, humidity, light, comfort (旧データは sensory)")
    cleaned = []
    ids = set()
    duplicates = 0
    for row in rows:
        event = row.get("event_id")
        if event:
            if event in ids:
                duplicates += 1
                continue
            ids.add(event)
        copy = dict(row)
        if copy.get("comfort") in (None, ""):
            copy["comfort"] = copy.get("sensory")
        cleaned.append({key: numeric(copy.get(key), key) for key in ENVIRONMENT + RATINGS})
    correlations, grouped = [], []
    for env in ENVIRONMENT:
        for rating in RATINGS:
            pairs = [(r[env], r[rating]) for r in cleaned if r[env] is not None and r[rating] is not None]
            rho, reason = spearman(pairs)
            correlations.append(dict(environment=env, rating=rating, n=len(pairs), rho=rho, status=reason))
            for score in range(1, 6):
                values = [x for x, y in pairs if y == score]
                grouped.append(dict(environment=env, rating=rating, score=score, n=len(values),
                                    median=statistics.median(values) if values else None,
                                    mean=statistics.mean(values) if values else None))
    return dict(input_rows=len(rows), analyzed_rows=len(cleaned), duplicate_event_ids_removed=duplicates,
                missing_or_invalid={key: sum(r[key] is None for r in cleaned) for key in ENVIRONMENT + RATINGS},
                correlations=correlations, grouped=grouped)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--output", type=Path, default=Path("analysis/results"))
    args = parser.parse_args()
    try:
        report = analyze(read_rows(args.input))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    for name in ("correlations", "grouped"):
        data = report[name]
        with (args.output / (name + ".csv")).open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(data[0]))
            writer.writeheader()
            writer.writerows(data)
    print(f"入力 {report['input_rows']} 件、重複除外後 {report['analyzed_rows']} 件。結果: {args.output}")
    print("Spearman 相関は記述的な関連を表す。因果関係・統計的有意差を示さない。")
    print("GL5549 は ADC 生値。反復測定・季節・個人差を考慮した推測統計は未実装。")


if __name__ == "__main__":
    main()
