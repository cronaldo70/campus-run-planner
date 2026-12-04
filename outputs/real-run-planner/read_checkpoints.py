"""Read visible checkpoint names from a USB screenshot using the existing OCR."""

from __future__ import annotations

import difflib
import json
import math
import re
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path


# Share the screenshot and OCR modules without loading the other planner.
sys.path.append(str(Path(__file__).resolve().parents[1] / "run-planner"))
from checkpoint_reader import (  # noqa: E402
    APP_ALIASES,
    DISTANCE,
    clean_checkpoint_name,
    extract_distance,
    flatten,
    group_rows,
    locate as trilaterate,
    ocr_boxes,
    ocr_lines,
)
from phone_screen import capture_usb_screen  # noqa: E402


HEADER = re.compile(r"自由打卡")
BUTTONS = ("开始乐跑", "长按暂停", "继续乐跑", "结束乐跑", "长按结束")
STATUS = re.compile(r"未打卡|已打卡")
APPROXIMATE_LABELS = {"蕙园", "文典阁西门", "篮球场南门"}
ANGLE = r"""(\d{1,3})[°º˚](\d{1,2})['′’](\d{1,2}(?:\.\d+)?)(?:["″”]|['′’]{2})"""
CHINESE_COORDS = re.compile(rf"([南北])纬{ANGLE}[，,]?([东西])经{ANGLE}")
ENGLISH_COORDS = re.compile(rf"{ANGLE}([NS])[，,]?{ANGLE}([EW])")

# Longest first: 东北侧 must be tried before 东侧 and 东.
DIRECTIONS = (
    "东北侧", "西北侧", "东南侧", "西南侧",
    "东北门", "西北门", "东南门", "西南门",
    "东北角", "西北角", "东南角", "西南角",
    "东侧", "西侧", "南侧", "北侧",
    "东门", "西门", "南门", "北门",
    "东边", "西边", "南边", "北边",
    "大门", "正门", "侧门", "后门", "门口", "入口", "出口",
    "楼前", "楼下", "前面", "后面", "广场", "附近", "旁",
    "东", "西", "南", "北",
)
# Direction words that map onto campus.json's generated 东/西/南/北侧 and 门 suffixes.
CANONICAL_DIR = {
    "东侧": "东侧", "西侧": "西侧", "南侧": "南侧", "北侧": "北侧",
    "东门": "东门", "西门": "西门", "南门": "南门", "北门": "北门",
    "东边": "东侧", "西边": "西侧", "南边": "南侧", "北边": "北侧",
    "东": "东侧", "西": "西侧", "南": "南侧", "北": "北侧",
    "东北侧": "东侧", "西北侧": "西侧", "东南侧": "东侧", "西南侧": "西侧",
    "东北门": "东门", "西北门": "西门", "东南门": "东门", "西南门": "西门",
    "大门": "南门", "正门": "南门",
}
# The app writes 人文楼东侧; the map often only has 人文楼.
BUILDING_SUFFIXES = ("", "楼", "馆", "园", "场", "中心", "大楼", "餐厅", "食堂", "广场")

CAMPUS_PREFIXES = (
    "安徽大学磬苑校区", "安徽大学(磬苑校区)", "安徽大学（磬苑校区）",
    "安大磬苑校区", "磬苑校区", "安徽大学", "安大",
)

# Common Chinese OCR confusions on campus building names.
OCR_CHAR_FIXES = str.maketrans({
    "磐": "磬",
    "馨": "磬",
    "警": "磬",
    "橘": "桔",
    "惠": "蕙",
    "慧": "蕙",
    "棧": "楼",
    "棱": "楼",
    "樓": "楼",
    "閣": "阁",
    "園": "园",
    "館": "馆",
    "場": "场",
    "門": "门",
    "東": "东",
    "側": "侧",
})

CN_NUMBERS = {
    "十": "10", "一": "1", "二": "2", "三": "3", "四": "4",
    "五": "5", "六": "6", "七": "7", "八": "8", "九": "9",
}

SYNONYM_SWAPS = (
    ("食堂", "餐厅"),
    ("餐厅", "食堂"),
    ("图书馆", "文典阁"),
    ("大学生活动中心", "适之楼"),
    ("学生活动中心", "适之楼"),
    ("体育馆", "主体育场"),
    ("体育场", "主体育场"),
    ("北体育场", "主体育场"),
    ("北体", "主体育场"),
    ("田径场", "主体育场"),
    ("操场", "主体育场"),
)

# Unified alias table shared with checkpoint_reader.
ALIASES = dict(APP_ALIASES)

GENERATED = Path(__file__).resolve().parent / "generated"
UNRESOLVED = GENERATED / "unresolved.txt"
LEARNED = GENERATED / "learned_checkpoints.json"
MAX_CHECKPOINTS = 8


@dataclass(frozen=True)
class CheckpointEntry:
    name: str
    metres: float | None
    punched: bool


def load_learned() -> dict[str, tuple[float, float]]:
    """Load locally learned / calibrated checkpoint coordinates."""
    if not LEARNED.is_file():
        return {}
    try:
        raw = json.loads(LEARNED.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[str, tuple[float, float]] = {}
    if isinstance(raw, dict):
        for name, item in raw.items():
            pt = item.get("point") if isinstance(item, dict) else item
            if isinstance(pt, (list, tuple)) and len(pt) == 2:
                try:
                    out[str(name)] = (float(pt[0]), float(pt[1]))
                except (TypeError, ValueError):
                    continue
    return out


def save_learned(entries: dict[str, tuple[float, float]], *, source: str = "ranging") -> None:
    """Persist learned checkpoint coordinates so future runs recognise them instantly."""
    if not entries:
        return
    try:
        LEARNED.parent.mkdir(parents=True, exist_ok=True)
        existing = {}
        if LEARNED.is_file():
            try:
                loaded = json.loads(LEARNED.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    existing = loaded
            except (OSError, ValueError):
                existing = {}
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        for name, point in entries.items():
            key = str(name).strip()
            if not key:
                continue
            existing[key] = {
                "point": [round(float(point[0]), 2), round(float(point[1]), 2)],
                "source": source,
                "updated": stamp,
            }
        LEARNED.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def clear_learned() -> bool:
    """Delete the local learned checkpoint cache; returns True if removed."""
    try:
        if LEARNED.is_file():
            LEARNED.unlink()
            return True
    except OSError:
        pass
    return False


def merge_labels(base_labels: dict[str, tuple[float, float]]) -> dict[str, tuple[float, float]]:
    """Combine map labels with locally learned / calibrated coordinates (learned wins)."""
    merged = dict(base_labels)
    merged.update(load_learned())
    return merged


def _extract_entries_from_rows(rows: list[tuple[float, float, str]]) -> list[CheckpointEntry]:
    """Extract ordered checkpoint entries from top-to-bottom OCR rows."""
    entries: dict[str, CheckpointEntry] = {}
    in_list = False
    pending_name: str | None = None
    for _, _, raw in rows:
        text = flatten(raw)
        if not text:
            continue
        if "顺序打卡" in text:
            raise ValueError("该活动要求按顺序打卡。请按手机列出的顺序手动规划。")
        if HEADER.search(text) or text.startswith(("本跑区为自由打卡", "自由打卡")):
            in_list = True
            pending_name = None
            continue
        # OCR sometimes loses the header line; a "（距你 N 米）" row or status row is proof enough.
        metres = extract_distance(text)
        has_status = bool(STATUS.search(text))
        if not in_list:
            if metres is not None and ("距你" in text or "距离" in text):
                in_list = True
            else:
                continue
        if any(button in text for button in BUTTONS) or text in {"继续", "结束"}:
            break
        if text.startswith(("可自行安排", "本跑区", "请按顺序")):
            continue
        punched = "已打卡" in text
        label = clean_checkpoint_name(text)
        if text.startswith(("距你", "距离", "距离")) or (metres is not None and not label):
            if pending_name and metres is not None:
                entries[pending_name] = CheckpointEntry(pending_name, metres, punched)
                pending_name = None
            continue
        if not label and has_status:
            if pending_name and pending_name in entries and punched:
                prev = entries[pending_name]
                entries[pending_name] = CheckpointEntry(prev.name, prev.metres, True)
            continue
        if len(label) >= 2 and re.search(r"[\u4e00-\u9fff]", label):
            if label in entries:
                prev = entries[label]
                entries[label] = CheckpointEntry(
                    label,
                    metres if metres is not None else prev.metres,
                    punched or prev.punched,
                )
            else:
                entries[label] = CheckpointEntry(label, metres, punched)
            pending_name = label if metres is None else None
    if not entries or len(entries) > MAX_CHECKPOINTS:
        raise ValueError(
            f"未能确认打卡点列表（读到 {len(entries)} 个，最多 {MAX_CHECKPOINTS} 个）。"
            "请完整显示本次名单后重试。"
        )
    return list(entries.values())


def parse_boxes_entries(
    size: tuple[int, int],
    boxes: list[tuple[float, float, float, float, str]],
) -> tuple[list[CheckpointEntry], bool]:
    """Parse checkpoint entries and running state from pixel-aware OCR boxes."""
    _w, img_h = size
    # Locate the vertical band of the bottom checkpoint card using real Y pixels.
    header_y = None
    button_y = None
    flat_all = []
    for _x0, y0, _x1, y1, raw in boxes:
        text = flatten(raw)
        flat_all.append(text)
        if "顺序打卡" in text:
            raise ValueError("该活动要求按顺序打卡。请按手机列出的顺序手动规划。")
        if HEADER.search(text) or text.startswith("本跑区为自由打卡"):
            header_y = y1 if header_y is None else min(header_y, y1)
        if any(btn in text for btn in BUTTONS):
            if img_h <= 0 or y0 >= img_h * 0.65:
                button_y = y0 if button_y is None else min(button_y, y0)
    full_text = "".join(flat_all)
    running = ("开始乐跑" not in full_text) and (
        "长按暂停" in full_text or "继续乐跑" in full_text or "长按结束" in full_text
    )

    if header_y is not None:
        band_rows = group_rows(boxes, min_y=header_y - 4.0, max_y=button_y)
        # Re-inject a synthetic header so _extract_entries_from_rows knows we are inside the list.
        synthetic = [(0.0, header_y - 10.0, "自由打卡")] + [(x0, y0, text) for x0, y0, _, _, text in band_rows]
        return _extract_entries_from_rows(synthetic), running

    # Fallback when the header was dropped by OCR: merge rows in the lower half if image height known.
    min_y = img_h * 0.52 if img_h > 0 else None
    merged = group_rows(boxes, min_y=min_y, max_y=button_y)
    rows = [(x0, y0, text) for x0, y0, _, _, text in merged]
    if not rows:
        rows = [(x0, y0, text) for x0, y0, _, _, text in group_rows(boxes)]
    return _extract_entries_from_rows(rows), running


def checkpoint_rows(lines) -> list[str]:
    """Return ordered checkpoint names from OCR lines [(x, y, text)]."""
    entries = _extract_entries_from_rows(lines)
    return [entry.name for entry in entries]


def _normalise_variants(name: str) -> list[str]:
    """Generate cleaned, prefix-stripped, numeral-normalised and OCR-repaired variants."""
    base = clean_checkpoint_name(name) or flatten(name)
    seen: list[str] = []

    def add(value: str) -> None:
        value = value.strip()
        if value and value not in seen:
            seen.append(value)

    add(base)

    # Strip campus prefixes (e.g. 安徽大学磬苑校区文典阁西门 -> 文典阁西门).
    for item in list(seen):
        for prefix in CAMPUS_PREFIXES:
            if item.startswith(prefix) and len(item) > len(prefix) + 1:
                add(item[len(prefix):])

    # Expand or drop parenthesised qualifiers: 文典阁(西门) -> 文典阁西门 / 文典阁.
    for item in list(seen):
        if "(" in item or "（" in item:
            add(re.sub(r"[（()）]", "", item))
            stripped = re.sub(r"[（(][^）)]*[）)]", "", item).strip()
            if len(stripped) >= 2:
                add(stripped)

    # Normalise Chinese numerals & building counters (蕙园三栋 -> 蕙园3栋, 蕙园3号楼 -> 蕙园3栋).
    for item in list(seen):
        converted = re.sub(
            r"([一二三四五六七八九十])(?=栋|号楼|号宿舍楼|座|楼)",
            lambda m: CN_NUMBERS[m.group(1)],
            item,
        )
        converted = re.sub(r"(\d+)(?:号宿舍楼|号楼|楼)", r"\1栋", converted)
        add(converted)
        if re.search(r"[A-Za-z]座$", converted):
            add(converted[:-1] + "楼")

    # Repair frequent Windows OCR homoglyphs on campus names.
    for item in list(seen):
        repaired = item.translate(OCR_CHAR_FIXES)
        add(repaired)
        # "文典间" -> "文典阁"
        if "文典" in repaired:
            add(repaired.replace("文典间", "文典阁").replace("文典合", "文典阁"))

    # Synonym swaps (食堂 <-> 餐厅, 图书馆 -> 文典阁, 体育馆 -> 主体育场, etc.).
    for item in list(seen):
        for src, dst in SYNONYM_SWAPS:
            if src in item:
                add(item.replace(src, dst))
    return seen


def _code_tokens(text: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[A-Za-z]+|\d+", text.upper()))


def resolve_with_name(
    labels: dict[str, tuple[float, float]],
    name: str,
) -> tuple[str | None, tuple[float, float] | None]:
    """Match an OCR checkpoint name to (matched_label, coordinate).

    Order:
      1. exact match in labels
      2. cleaned / prefix-stripped / numeral-normalised / OCR-repaired / synonym variants in labels or ALIASES
      3. strip direction suffix -> resolve base via ALIASES / BUILDING_SUFFIXES -> re-attach canonical direction first, then fall back to base
      4. controlled fuzzy match (code tokens like 3栋 / C楼 must match, no wild false positives)
    """
    if not name:
        return None, None
    if name in labels:
        return name, labels[name]

    variants = _normalise_variants(name)
    for variant in variants:
        if variant in labels:
            return variant, labels[variant]
        alias = ALIASES.get(variant)
        if alias and alias in labels:
            return alias, labels[alias]

    # Strip direction suffixes and recombine with canonical directions or aliases.
    for variant in variants:
        for suffix in DIRECTIONS:
            if not variant.endswith(suffix):
                continue
            base = variant[: -len(suffix)]
            if len(base) < 2:
                continue
            canon_dir = CANONICAL_DIR.get(suffix)
            # First try mapping the base through ALIASES, preserving direction when possible.
            alias_base = ALIASES.get(base)
            if alias_base:
                if canon_dir and (alias_base + canon_dir) in labels:
                    key = alias_base + canon_dir
                    return key, labels[key]
                if (alias_base + suffix) in labels:
                    key = alias_base + suffix
                    return key, labels[key]
                if alias_base in labels:
                    return alias_base, labels[alias_base]
            # Try adding building suffixes (e.g. 人文东侧 -> 人文楼东侧 -> 人文楼).
            for tail in BUILDING_SUFFIXES:
                cand_base = base + tail
                if canon_dir and (cand_base + canon_dir) in labels:
                    key = cand_base + canon_dir
                    return key, labels[key]
                if (cand_base + suffix) in labels:
                    key = cand_base + suffix
                    return key, labels[key]
                if cand_base in labels:
                    return cand_base, labels[cand_base]

    # Controlled fuzzy match: protect numeric/letter building codes from cross-matching.
    all_keys = list(labels.keys())
    for variant in variants:
        v_codes = _code_tokens(variant)
        pool = [k for k in all_keys if not (v_codes and _code_tokens(k) and v_codes != _code_tokens(k))]
        close = difflib.get_close_matches(variant, pool, n=1, cutoff=0.78)
        if close:
            return close[0], labels[close[0]]

    # Short 3-character OCR 1-char typo rescue (e.g. 榴园错1字 -> no; 文典间 -> 文典阁, 人文棧 -> 人文楼).
    base_keys = [
        k for k in all_keys
        if not any(k.endswith(d) for d in ("东侧", "西侧", "南侧", "北侧", "东门", "西门", "南门", "北门"))
    ]
    for variant in variants:
        v_codes = _code_tokens(variant)
        for suffix in ("", *DIRECTIONS):
            if suffix and not variant.endswith(suffix):
                continue
            stem = variant[: -len(suffix)] if suffix else variant
            if len(stem) < 3:
                continue
            canon_dir = CANONICAL_DIR.get(suffix) if suffix else None
            pool = [k for k in base_keys if len(k) == len(stem) and not (v_codes and _code_tokens(k) and v_codes != _code_tokens(k))]
            best_key, best_matches = None, 0
            for key in pool:
                same = sum(1 for a, b in zip(stem, key) if a == b)
                if same >= len(stem) - 1 and same >= 2 and same > best_matches:
                    best_key, best_matches = key, same
            if best_key is not None:
                if canon_dir and (best_key + canon_dir) in labels:
                    k = best_key + canon_dir
                    return k, labels[k]
                return best_key, labels[best_key]

    return None, None


def resolve(labels: dict[str, tuple[float, float]], name: str):
    """Match an OCR checkpoint name to a coordinate, tolerating small differences."""
    _matched, point = resolve_with_name(labels, name)
    return point


def note_unresolved(names):
    """Keep a list of names the map does not know, so they can be added later."""
    if not names:
        return
    try:
        UNRESOLVED.parent.mkdir(exist_ok=True)
        known = set()
        if UNRESOLVED.is_file():
            known = {line.strip() for line in UNRESOLVED.read_text(encoding="utf-8").splitlines()}
        fresh = [name for name in names if name not in known]
        if fresh:
            with UNRESOLVED.open("a", encoding="utf-8") as handle:
                for name in fresh:
                    handle.write(name + "\n")
    except OSError:
        pass


def screen_boxes(screen: bytes | None = None):
    """Capture (if needed) and OCR a screenshot, returning ((w, h), boxes)."""
    if screen is None:
        screen = capture_usb_screen()
    with tempfile.TemporaryDirectory(prefix="real-run-screen-") as folder:
        image = Path(folder) / "screen.png"
        image.write_bytes(screen)
        return ocr_boxes(image)


def screen_lines(screen: bytes | None = None):
    _size, boxes = screen_boxes(screen)
    return [(int(round(x0)), int(round(y0)), text) for x0, y0, _x1, _y1, text in boxes]


def read_screen_entries(screen: bytes | None = None):
    """Single-OCR parse returning (entries, running, size, boxes)."""
    size, boxes = screen_boxes(screen)
    entries, running = parse_boxes_entries(size, boxes)
    return entries, running, size, boxes


def read_checkpoints(labels, screen=None, *, include_learned=True):
    """Read visible checkpoints and resolve each name to a map coordinate."""
    lookup = merge_labels(labels) if include_learned else labels
    entries, _running, _size, _boxes = read_screen_entries(screen)
    resolved = [(entry.name, resolve(lookup, entry.name)) for entry in entries]
    note_unresolved([name for name, point in resolved if point is None])
    return resolved


def _vantage_points(data: dict, network) -> list[tuple[float, float]]:
    """Pick 3 well-spread on-campus road points for trilaterating unknown checkpoints."""
    rings = data.get("campus") or []
    if rings:
        pts = [pt for ring in rings for pt in ring]
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        low_x, high_x = min(xs), max(xs)
        low_y, high_y = min(ys), max(ys)
    else:
        low_x, low_y, high_x, high_y = data["bounds"]
    span_x, span_y = high_x - low_x, high_y - low_y
    wanted = [
        (low_x + 0.30 * span_x, low_y + 0.25 * span_y),
        (high_x - 0.28 * span_x, low_y + 0.30 * span_y),
        (low_x + 0.48 * span_x, high_y - 0.25 * span_y),
    ]
    picked, seen = [], set()
    for target in wanted:
        pos = network.nearest(target)
        if pos is None:
            continue
        key = (round(pos.point[0], 1), round(pos.point[1], 1))
        if key not in seen:
            seen.add(key)
            picked.append(pos.point)
    return picked


def locate_unknown_checkpoints(
    target_names: list[str],
    data: dict,
    network,
    *,
    site=None,
    settle: float = 5.0,
    progress=None,
    persist: bool = True,
) -> dict[str, dict]:
    """Trilaterate unknown/approximate checkpoints by moving the simulated fix to 3 road points.

    Always restores real location in a ``finally`` block. Never call while a run is active.
    """
    import location_sim as sim

    say = progress or (lambda _msg: None)
    targets = {clean_checkpoint_name(n) or n.strip() for n in target_names if n}
    if not targets:
        return {}
    vantages = _vantage_points(data, network)
    if len(vantages) < 2:
        raise RuntimeError("校园路网可用测距点不足，无法三点测距。")

    readings: dict[str, list[tuple[tuple[float, float], float]]] = {}
    previous: dict[str, float] = {}
    try:
        for idx, vantage in enumerate(vantages, 1):
            say(f"自动测距定位未知打卡点（{idx}/{len(vantages)}）：移动定位中…")
            sim.hold(vantage, seconds=settle)
            entries, running, _size, _boxes = read_screen_entries(None)
            if running:
                raise RuntimeError("检测到跑步已开始，立即中止测距并恢复真实定位。")
            current = {
                (clean_checkpoint_name(e.name) or e.name): e.metres
                for e in entries if e.metres is not None
            }
            # App sometimes lags a second or two before refreshing distances.
            if previous and current and all(
                abs(previous.get(k, -1.0) - v) < 1.0 for k, v in current.items() if k in targets
            ):
                say(f"自动测距（{idx}/{len(vantages)}）：等待 App 刷新距离…")
                time.sleep(max(3.0, settle * 0.6))
                entries, running, _size, _boxes = read_screen_entries(None)
                if running:
                    raise RuntimeError("检测到跑步已开始，立即中止测距并恢复真实定位。")
                current = {
                    (clean_checkpoint_name(e.name) or e.name): e.metres
                    for e in entries if e.metres is not None
                }
            previous = current
            for name, metres in current.items():
                if name in targets and 0.0 <= metres <= 2200.0:
                    readings.setdefault(name, []).append((vantage, metres))
    finally:
        say("测距完成，正在恢复手机真实定位…")
        try:
            sim.stop_simulation()
        except Exception:
            pass

    solved: dict[str, dict] = {}
    to_save: dict[str, tuple[float, float]] = {}
    for name, obs in readings.items():
        if len(obs) < 2:
            continue
        if max(m for _, m in obs) - min(m for _, m in obs) <= 1.0:
            # Stale distances that did not respond to simulated movement.
            continue
        try:
            raw_pt = trilaterate(obs)
        except Exception:
            continue
        residuals = [abs(math.dist(raw_pt, centre) - metres) for centre, metres in obs]
        err = max(residuals)
        if err > 65.0:
            continue
        if site is not None and not site.inside(raw_pt):
            continue
        pos = network.nearest(raw_pt)
        final_pt = pos.point if (pos is not None and pos.offset <= 50.0) else raw_pt
        solved[name] = {
            "point": final_pt,
            "raw_point": raw_pt,
            "error": err,
            "samples": len(obs),
        }
        to_save[name] = final_pt

    if persist and to_save:
        save_learned(to_save, source="ranging")
    return solved


def compass_coordinates(lines):
    """Extract a latitude/longitude pair from the iPhone Compass screen."""
    text = "".join(flatten(line) for _, _, line in lines).upper()
    match = CHINESE_COORDS.search(text)
    if match:
        ns, lat_d, lat_m, lat_s, ew, lon_d, lon_m, lon_s = match.groups()
    elif match := ENGLISH_COORDS.search(text):
        lat_d, lat_m, lat_s, ns, lon_d, lon_m, lon_s, ew = match.groups()
    else:
        raise ValueError("没有读到经纬度。请在手机打开「指南针」并显示坐标，或对照苹果地图手动标起点。")

    def decimal(degrees, minutes, seconds, limit):
        minutes, seconds = int(minutes), float(seconds)
        value = int(degrees) + minutes / 60 + seconds / 3600
        if minutes >= 60 or seconds >= 60 or value > limit:
            raise ValueError("指南针的坐标识别有误，请重试或手动标起点。")
        return value

    latitude = decimal(lat_d, lat_m, lat_s, 90)
    longitude = decimal(lon_d, lon_m, lon_s, 180)
    return (-latitude if ns in ("S", "南") else latitude, -longitude if ew in ("W", "西") else longitude)


def read_phone_coordinates():
    return compass_coordinates(screen_lines(None))
