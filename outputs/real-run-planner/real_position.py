"""Work out where the phone really is, without anyone typing coordinates.

The Compass app stopped showing lat/lon in iOS 16 (it prints the city name
instead - verified on iOS 27.2: only "106° 东" and "安徽省合肥市"), so the old
"switch to Compass and read the numbers" step cannot work. This module gets the
position from the running app itself:

* the checkpoint list prints "距你 N 米" next to every checkpoint, and those
  numbers are measured from the phone's real position as long as no simulated
  location is active;
* two distances put you at one of two mirror points, three or more pin you down
  exactly;
* the map band centres on the user's blue/green location dot and prints nearby
  POI names; using real OCR pixel boxes breaks mirror ties and even recovers
  from a mis-located checkpoint in the map table.

Note on buildings vs water: users normally click "读取真实起点" while sitting
indoors (dormitory / teaching building), so a candidate inside a building is
expected and only lightly disfavoured compared to open road, whereas water is
still heavily penalised.
"""

from __future__ import annotations

import io
import itertools
import math
import re
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1] / "run-planner"))

import checkpoint_reader as reader  # noqa: E402
import read_checkpoints as cp_reader  # noqa: E402


MIN_RANGE = 0.0
MAX_RANGE = 1800.0
WATER_PENALTY = 600.0
BUILDING_PENALTY = 5.0
# Kept for backwards compatibility with scripts referencing the old name.
BLOCK_PENALTY = WATER_PENALTY
OUTSIDE_PENALTY = 400.0

MAP_SKIP_WORDS = (
    "公里", "配速", "用时", "GPS", "信号", "打卡", "乐跑", "未打卡", "已打卡",
    "开始", "暂停", "继续", "结束", "本跑区", "自由", "顺序", "4G", "5G", "WiFi",
)
MAP_GENERIC_NAMES = {
    "安徽大学", "安大", "磬苑校区", "安徽大学磬苑校区", "安徽大学(磬苑校区)",
    "合肥", "合肥市", "九龙路", "翡翠路", "紫云路", "容成路", "集贤路", "环翠路",
    "独秀大道", "至诚大道", "至坚路",
}


@dataclass
class Candidate:
    point: tuple[float, float]
    score: float
    inside: bool
    road: float
    blocked: str
    last: float | None = None
    misfit: float = 0.0

    @property
    def error(self) -> float:
        """RMS distance error implied by the readings, in metres."""
        return math.sqrt(max(0.0, self.misfit))

    @property
    def usable(self) -> bool:
        return self.blocked != "水域" and self.inside and self.road <= 65.0


@dataclass
class Fix:
    point: tuple[float, float]
    method: str
    residual: float
    note: str = ""
    alternative: tuple[float, float] | None = None
    candidates: list[Candidate] = field(default_factory=list)


def circle_pair(a, ra, b, rb):
    """Intersections of two distance circles (empty, one or two points)."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    d = math.hypot(dx, dy)
    if d < 1e-9 or d > ra + rb or d < abs(ra - rb):
        return []
    along = (ra * ra - rb * rb + d * d) / (2 * d)
    height2 = ra * ra - along * along
    height = math.sqrt(max(0.0, height2))
    mx, my = a[0] + along * dx / d, a[1] + along * dy / d
    if height < 1e-6:
        return [(mx, my)]
    ox, oy = -dy / d * height, dx / d * height
    return [(mx + ox, my + oy), (mx - ox, my - oy)]


def _near_tangent_seeds(a, ra, b, rb):
    """Fallback seeds when two circles narrowly miss due to approximate map pins."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    d = math.hypot(dx, dy)
    if d < 1e-9:
        return []
    ux, uy = dx / d, dy / d
    if d > ra + rb and d - (ra + rb) <= 200.0:
        along = ra + 0.5 * (d - ra - rb)
    elif d < abs(ra - rb) and abs(ra - rb) - d <= 200.0:
        if ra >= rb:
            along = 0.5 * (ra + d + rb)
        else:
            along = -0.5 * (rb - d - ra)
    else:
        return []
    mx, my = a[0] + ux * along, a[1] + uy * along
    nx, ny = -uy, ux
    return [(mx, my), (mx + nx * 35.0, my + ny * 35.0), (mx - nx * 35.0, my - ny * 35.0)]


def _ocr_screen(screen: bytes):
    with tempfile.TemporaryDirectory(prefix="real-run-pos-") as folder:
        shot = Path(folder) / "screen.png"
        shot.write_bytes(screen)
        return reader.ocr_boxes(shot)


def _screen_distances(labels, screen=None, *, ocr_result=None):
    """Extract [(resolved_or_raw_name, metres)] using the unified checkpoint parser."""
    if ocr_result is None:
        if screen is None:
            from phone_screen import capture_usb_screen

            screen = capture_usb_screen()
        ocr_result = _ocr_screen(screen)
    size, boxes = ocr_result
    raw_pairs: list[tuple[str, float]] = []
    try:
        entries, _running = cp_reader.parse_boxes_entries(size, boxes)
        raw_pairs = [(entry.name, float(entry.metres)) for entry in entries if entry.metres is not None]
    except ValueError:
        # Synthesised images or alternative layouts without a 「自由打卡」 header.
        lines = [(int(round(x0)), int(round(y0)), text) for x0, y0, _x1, _y1, text in boxes]
        raw_pairs = [(name, float(metres)) for name, metres in reader.parse(lines)]

    if not raw_pairs:
        flat = reader.flatten("".join(text for *_coords, text in boxes))
        if "开始乐跑" in flat:
            raise ValueError("屏幕上还没有打卡点距离：请等地图上的打卡点加载出来再读。")
        raise ValueError("屏幕上没有可用的「距你」距离，先把步道乐跑停在打卡点列表页。")

    lookup = cp_reader.merge_labels(labels)
    seen: set[str] = set()
    ordered: list[tuple[str, float]] = []
    unmatched: list[str] = []
    for raw_name, metres in raw_pairs:
        matched_name, _pt = cp_reader.resolve_with_name(lookup, raw_name)
        chosen = matched_name or raw_name
        if matched_name is None:
            unmatched.append(raw_name)
        key = reader.flatten(chosen)
        if not key or key in seen or not MIN_RANGE <= metres <= MAX_RANGE:
            continue
        seen.add(key)
        ordered.append((chosen, metres))

    if not ordered:
        far = [(name, metres) for name, metres in raw_pairs if metres > MAX_RANGE]
        if far:
            raise ValueError(
                "屏幕上的距离是 "
                + "、".join(f"{reader.flatten(name)} {metres / 1000:.2f} 公里" for name, metres in far)
                + "：这时手机还在上一次模拟跑的位置上，先点「停止并恢复真实定位」，等蓝点回到你身边再读。"
            )
        raise ValueError("屏幕上没有可用的「距你」距离，先把步道乐跑停在打卡点列表页。")
    return ordered, unmatched, ocr_result


def distances_from_screen(labels, screen=None, *, ocr_result=None):
    """[(name, metres)] straight off the checkpoint list, in list order."""
    ordered, _unmatched, _ocr = _screen_distances(labels, screen=screen, ocr_result=ocr_result)
    return ordered


def _misfit_mse(point, known):
    """Mean squared range error (m^2), so sqrt(misfit) is the RMS error in metres."""
    if not known:
        return 0.0
    return sum((math.dist(point, center) - metres) ** 2 for center, metres in known) / len(known)


def _pattern_search(start, known, steps=(40.0, 10.0, 3.0, 1.0)):
    """Cheap downhill walk on the mean squared range error."""
    x, y = start
    best = _misfit_mse((x, y), known)
    for step in steps:
        improved = True
        while improved:
            improved = False
            for dx, dy in ((step, 0.0), (-step, 0.0), (0.0, step), (0.0, -step),
                           (step, step), (step, -step), (-step, step), (-step, -step)):
                trial = (x + dx, y + dy)
                value = _misfit_mse(trial, known)
                if value < best - 1e-9:
                    x, y, best = trial[0], trial[1], value
                    improved = True
    return (x, y), best


def _detect_location_dot(screen: bytes | None, size: tuple[int, int]) -> tuple[float, float]:
    """Locate the app's green/blue location dot in screenshot pixels, defaulting to map centre."""
    w, h = size
    default = (w * 0.5, h * 0.5) if (w > 0 and h > 0) else (0.0, 0.0)
    if not screen or w <= 0 or h <= 0:
        return default
    try:
        from PIL import Image
    except ImportError:
        return default
    try:
        img = Image.open(io.BytesIO(screen)).convert("RGB")
        iw, ih = img.size
        # The dot sits in the middle viewport band; avoid top stats and bottom green button.
        x_lo, x_hi = int(iw * 0.35), int(iw * 0.65)
        y_lo, y_hi = int(ih * 0.28), int(ih * 0.70)
        step = max(2, min(iw, ih) // 320)
        px = img.load()
        xs, ys = [], []
        for yy in range(y_lo, y_hi, step):
            for xx in range(x_lo, x_hi, step):
                r, g, b = px[xx, yy]
                # 步道乐跑's current-location dot is vivid teal-green (#18a060..#28b878),
                # distinct from pale AMap grass (R~130-160) and bright neon run tracks (B<50, G>220).
                if r < 70 and 125 <= g <= 210 and 65 <= b <= 155 and (g - r) >= 75:
                    xs.append(xx)
                    ys.append(yy)
        if 8 <= len(xs) <= 800:
            xs.sort()
            ys.sort()
            # Reject scattered hits; a true circular dot has tight interquartile spread.
            q1, q3 = len(xs) // 4, (len(xs) * 3) // 4
            spread_x = xs[q3] - xs[q1]
            spread_y = ys[q3] - ys[q1]
            if spread_x <= iw * 0.08 and spread_y <= ih * 0.08:
                return (float(xs[len(xs) // 2]), float(ys[len(ys) // 2]))
    except Exception:
        pass
    return default


def _clean_map_text(raw: str) -> str:
    """Normalise an AMap POI text line without destroying dorm numbers like 蕙园3栋."""
    text = reader.flatten(raw)
    # Strip icon-induced leading/isolated zeros before Chinese words, keeping digits inside 1栋/10栋.
    text = re.sub(r"(?:^|(?<=[\u4e00-\u9fff]))[0Oo◎●○]+(?=[\u4e00-\u9fff])", "", text)
    text = text.translate(cp_reader.OCR_CHAR_FIXES)
    return text


def _box_distance_to_point(x0: float, y0: float, x1: float, y1: float, px: float, py: float) -> float:
    """Euclidean pixel distance from point (px, py) to the bounding rectangle."""
    dx = max(x0 - px, 0.0, px - x1)
    dy = max(y0 - py, 0.0, py - y1)
    return math.hypot(dx, dy)


def map_anchors(labels, screen=None, *, ocr_result=None) -> list[tuple[tuple[float, float], str, float]]:
    """Return known campus POIs visible on the map, sorted nearest-first to the blue dot.

    Uses real OCR pixel bounding boxes so multi-column OCR order never picks a
    distant corner label, joins 2-line wrapped AMap POI names (e.g. 安徽大学磬 +
    苑校区榴园), and tolerates icon-induced '0' noise as well as numbered dorms.
    """
    if ocr_result is None:
        if screen is None:
            return []
        ocr_result = _ocr_screen(screen)
    size, boxes = ocr_result
    img_w, img_h = size
    if not boxes:
        return []

    has_pixels = img_w > 0 and img_h > 0 and any(b[2] > b[0] and b[3] > b[1] for b in boxes)

    if has_pixels:
        card_bottom = img_h * 0.17
        list_top = img_h * 0.76
        for _x0, y0, _x1, y1, raw in boxes:
            flat = reader.flatten(raw)
            if y0 < img_h * 0.25 and any(w in flat for w in ("平均配速", "用时", "已打卡", "GPS", "信号")):
                card_bottom = max(card_bottom, y1 + 12.0)
            if y0 > img_h * 0.55 and ("自由打卡" in flat or "顺序打卡" in flat or "距你" in flat):
                list_top = min(list_top, y0 - 8.0)
        map_boxes = [
            b for b in boxes
            if card_bottom <= (b[1] + b[3]) * 0.5 <= list_top
        ]
        dot_x, dot_y = _detect_location_dot(screen, size)
    else:
        map_boxes = []
        for b in boxes:
            flat = reader.flatten(b[4])
            if "距你" in flat or "自由打卡" in flat or "顺序打卡" in flat:
                break
            map_boxes.append(b)
        if not map_boxes:
            return []
        mid = map_boxes[len(map_boxes) // 2]
        dot_x, dot_y = (mid[0] + mid[2]) * 0.5, (mid[1] + mid[3]) * 0.5

    if not map_boxes:
        return []

    # Build candidate snippets: single boxes plus vertically adjacent wrapped 2-line POIs.
    snippets: list[tuple[float, float, float, float, str]] = list(map_boxes)
    if has_pixels:
        for i, a in enumerate(map_boxes):
            ha = max(16.0, a[3] - a[1])
            for b in map_boxes[i + 1:]:
                gap_y = b[1] - a[3]
                if gap_y < -ha * 0.3:
                    continue
                if gap_y > ha * 1.35:
                    continue
                overlap_x = min(a[2], b[2]) - max(a[0], b[0])
                if overlap_x > -ha * 0.5:
                    snippets.append((
                        min(a[0], b[0]), min(a[1], b[1]),
                        max(a[2], b[2]), max(a[3], b[3]),
                        a[4] + " " + b[4],
                    ))

    # Build searchable name table: labels + ALIASES pointing into labels, longest first.
    lookup = cp_reader.merge_labels(labels)
    search_table: dict[str, tuple[str, tuple[float, float]]] = {}
    for name, pt in lookup.items():
        if len(name) >= 2 and name not in MAP_GENERIC_NAMES:
            search_table[name] = (name, tuple(pt))
    for alias, target in cp_reader.ALIASES.items():
        if len(alias) >= 2 and target in lookup and alias not in search_table and alias not in MAP_GENERIC_NAMES:
            search_table[alias] = (target, tuple(lookup[target]))
    sorted_keys = sorted(search_table, key=len, reverse=True)

    best_by_target: dict[str, tuple[tuple[float, float], str, float]] = {}
    for x0, y0, x1, y1, raw in snippets:
        flat = reader.flatten(raw)
        if not flat or not re.search(r"[\u4e00-\u9fff]{2,}", flat):
            continue
        if any(word in flat for word in MAP_SKIP_WORDS):
            continue
        cleaned = _clean_map_text(raw)
        if not cleaned:
            continue
        for key in sorted_keys:
            pos = cleaned.find(key)
            if pos < 0:
                continue
            target_name, target_pt = search_table[key]
            # Estimate horizontal span of the matched substring inside wide merged lines.
            if has_pixels and len(cleaned) > len(key) and x1 > x0:
                frac_l = pos / len(cleaned)
                frac_r = (pos + len(key)) / len(cleaned)
                sx0 = x0 + (x1 - x0) * frac_l
                sx1 = x0 + (x1 - x0) * frac_r
            else:
                sx0, sx1 = x0, x1
            dist_px = _box_distance_to_point(sx0, y0, sx1, y1, dot_x, dot_y)
            prev = best_by_target.get(target_name)
            if prev is None or dist_px < prev[2]:
                best_by_target[target_name] = (target_pt, target_name, dist_px)
            # Keep scanning in case a wide line contains two distinct POIs (e.g. 后勤服务中心 + 榴园).
            cleaned = cleaned[:pos] + (" " * len(key)) + cleaned[pos + len(key):]

    anchors = sorted(best_by_target.values(), key=lambda item: item[2])
    return anchors


def map_anchor(labels, screen=None, *, ocr_result=None):
    """Read the closest known place name the app prints next to its blue/green dot."""
    anchors = map_anchors(labels, screen=screen, ocr_result=ocr_result)
    return anchors[0] if anchors else None


def _score(
    point,
    *,
    inside,
    road,
    blocked,
    last,
    misfit=0.0,
    anchor=None,
    anchors=None,
    img_width=0,
):
    is_inside = inside(point) if inside else True
    offset = road(point) if road else 0.0
    obstacle = blocked(point) if blocked else ""
    score = offset + (0.0 if is_inside else OUTSIDE_PENALTY)
    if obstacle == "水域":
        score += WATER_PENALTY
    elif obstacle:
        # Standing indoors (dorm / teaching building) is the normal case when running
        # from a desk; keep a gentle nudge toward open road without killing the real fix.
        score += BUILDING_PENALTY
    distance_last = math.dist(point, last) if last else None
    if distance_last is not None and distance_last > 5:
        score += min(60.0, distance_last * 0.05)
    # Both mirror points fit the circles equally; the POI printed beside the blue dot
    # breaks the tie cleanly when its pixel distance confirms it is near the dot.
    if anchor is not None:
        px_dist = anchor[2] if len(anchor) >= 3 else 0.0
        close_to_dot = (img_width <= 0) or (px_dist <= img_width * 0.35)
        weight = 0.65 if close_to_dot else 0.25
        cap = 240.0 if close_to_dot else 110.0
        score += min(cap, math.dist(point, anchor[0]) * weight)
    if anchors and len(anchors) > 1:
        for extra in anchors[1:3]:
            score += min(35.0, math.dist(point, extra[0]) * 0.06)
    # Soft range-misfit penalty (RMS metres).
    score += min(300.0, math.sqrt(max(0.0, misfit)) * 1.5)
    return Candidate(point, score, is_inside, offset, obstacle, distance_last, misfit)


MIN_BASELINE = 20.0


def _distinct(known):
    """Collapse checkpoint names that share one spot.

    The generated table gives 人文楼东侧 and 人文楼东门 the same coordinate, and the
    app can list both; two circles with one centre say nothing, so only the first of
    each cluster keeps its distance.
    """
    out = []
    for item in known:
        point = item[0]
        if any(math.dist(point, other[0]) < MIN_BASELINE for other in out):
            continue
        out.append(item)
    return out


def _ring(start, metres, count=72):
    """Points ``metres`` away from ``start``: all that one distance can tell us."""
    if metres <= 1.0:
        return [start]
    return [(start[0] + metres * math.cos(2 * math.pi * i / count),
             start[1] + metres * math.sin(2 * math.pi * i / count)) for i in range(count)]


def _solve_known(
    known: list[tuple[tuple[float, float], float]],
    *,
    inside=None,
    road=None,
    blocked=None,
    last=None,
    anchor=None,
    anchors=None,
    img_width=0,
) -> list[Candidate]:
    if len(known) == 1:
        point, metres = known[0]
        seeds = list(_ring(point, metres))
        if anchor is not None:
            # Project the map anchor directly onto the distance circle as an extra seed.
            dx, dy = anchor[0][0] - point[0], anchor[0][1] - point[1]
            span = math.hypot(dx, dy)
            if span > 1e-6 and metres > 1.0:
                seeds.append((point[0] + dx / span * metres, point[1] + dy / span * metres))
            seeds.append(anchor[0])
        scored, seen_pts = [], []
        for seed in seeds:
            found, misfit = _pattern_search(seed, known)
            if any(math.dist(found, other) < 3.0 for other in seen_pts):
                continue
            seen_pts.append(found)
            scored.append(_score(found, inside=inside, road=road, blocked=blocked,
                                 last=last, misfit=misfit, anchor=anchor, anchors=anchors,
                                 img_width=img_width))
        scored.sort(key=lambda item: item.score)
        return scored

    ordered = sorted(known, key=lambda item: item[1])
    seeds = []
    for (a, ra), (b, rb) in itertools.combinations(ordered, 2):
        hits = circle_pair(a, ra, b, rb)
        if hits:
            seeds.extend(hits)
        else:
            seeds.extend(_near_tangent_seeds(a, ra, b, rb))
    try:
        seeds.append(tuple(reader.locate(known)))
    except ValueError:
        pass
    seeds.append((sum(c[0] for c, _ in known) / len(known),
                  sum(c[1] for c, _ in known) / len(known)))
    if anchor is not None:
        seeds.append(anchor[0])

    scored, points = [], []
    for seed in seeds:
        point, misfit = _pattern_search(seed, known)
        if any(math.dist(point, other) < 3.0 for other in points):
            continue
        points.append(point)
        scored.append(_score(point, inside=inside, road=road, blocked=blocked,
                             last=last, misfit=misfit, anchor=anchor, anchors=anchors,
                             img_width=img_width))
    scored.sort(key=lambda item: item.score)
    return scored


def _match_pairs(pairs, stations):
    """Map (name, metres) pairs onto (point, metres, resolved_name) using tolerant resolution."""
    out = []
    for name, metres in pairs:
        pt = stations.get(name)
        matched = name
        if pt is None:
            matched, pt = cp_reader.resolve_with_name(stations, name)
        if pt is not None:
            out.append((tuple(pt), float(metres), matched or name))
    return _distinct(out)


def candidates(
    pairs,
    stations,
    *,
    inside=None,
    road=None,
    blocked=None,
    last=None,
    anchor=None,
    anchors=None,
    img_width=0,
):
    """Every point consistent with the distances, ranked by plausibility."""
    matched = _match_pairs(pairs, stations)
    known = [(pt, metres) for pt, metres, _name in matched]
    if not known:
        raise ValueError("能对上的打卡点不足两个，起点无法反解，请在地图上点选。")
    scored = _solve_known(
        known,
        inside=inside, road=road, blocked=blocked,
        last=last, anchor=anchor, anchors=anchors, img_width=img_width,
    )
    if not scored:
        raise ValueError("这几组距离解不出位置，请重读一次屏幕。")
    return scored


def resolve(
    pairs,
    stations,
    *,
    inside=None,
    road=None,
    blocked=None,
    last=None,
    anchor=None,
    anchors=None,
    img_width=0,
):
    """Best position plus a sentence explaining how sure we are."""
    matched = _match_pairs(pairs, stations)
    if not matched:
        if anchor is not None and (img_width <= 0 or anchor[2] <= img_width * 0.25):
            cand = _score(anchor[0], inside=inside, road=road, blocked=blocked,
                          last=last, misfit=0.0, anchor=anchor, anchors=anchors, img_width=img_width)
            note = (f"打卡点名暂未在底图里匹配上，已先按蓝点旁「{anchor[1]}」估算起点，"
                    "请在地图上核对「起」标记。")
            return Fix(cand.point, "蓝点旁地名估算", 0.0, note, None, [cand])
        raise ValueError("能对上的打卡点不足两个，起点无法反解，请在地图上点选。")

    known = [(pt, metres) for pt, metres, _name in matched]
    scored = _solve_known(
        known,
        inside=inside, road=road, blocked=blocked,
        last=last, anchor=anchor, anchors=anchors, img_width=img_width,
    )
    if not scored:
        raise ValueError("这几组距离解不出位置，请重读一次屏幕。")

    best = scored[0]
    dropped_note = ""

    # Outlier recovery: if one map pin has a badly wrong coordinate (e.g. 篮球场南门
    # mapped to the south court while the app measures a north court 800 m away),
    # the circles disagree (RMS > 25 m) and the joint fix drifts far from the blue-dot
    # POI. Drop one inconsistent pin at a time and check if the remaining pin(s) match
    # both the printed distance(s) and the nearby map anchor cleanly.
    anchor_px = anchor[2] if (anchor is not None and len(anchor) >= 3) else 0.0
    anchor_is_near_dot = anchor is not None and (img_width <= 0 or anchor_px <= img_width * 0.32)
    if len(matched) >= 2 and best.error > 25.0 and anchor_is_near_dot:
        anchor_dist_all = math.dist(best.point, anchor[0])
        if anchor_dist_all > 160.0:
            best_sub = None
            for drop_idx in range(len(matched)):
                sub_known = [(pt, metres) for idx, (pt, metres, _) in enumerate(matched) if idx != drop_idx]
                sub_scored = _solve_known(
                    sub_known,
                    inside=inside, road=road, blocked=blocked,
                    last=last, anchor=anchor, anchors=anchors, img_width=img_width,
                )
                if not sub_scored:
                    continue
                cand = sub_scored[0]
                d_anchor = math.dist(cand.point, anchor[0])
                if cand.usable and cand.error <= 20.0 and d_anchor <= 120.0:
                    if best_sub is None or (d_anchor + cand.error) < best_sub[0]:
                        best_sub = (d_anchor + cand.error, drop_idx, cand, sub_scored)
            if best_sub is not None:
                _rank, drop_idx, sub_cand, sub_scored = best_sub
                drop_pt, drop_m, drop_name = matched[drop_idx]
                discrepancy = abs(math.dist(sub_cand.point, drop_pt) - drop_m)
                scored = sub_scored
                best = sub_cand
                dropped_note = (
                    f"注意：「{drop_name}」在底图中的坐标与测距偏差约 {discrepancy:.0f} 米，"
                    f"已暂忽略该点，结合其余距离和蓝点旁「{anchor[1]}」算出起点；"
                    "建议通过「工具 → 校准当前打卡点坐标」重新校准。"
                )

    rival = scored[1] if len(scored) > 1 else None
    note = dropped_note
    if not note and len(known) == 1:
        if anchor is not None:
            note = f"仅 1 个已知打卡点距离，已结合蓝点旁「{anchor[1]}」定位，请在地图核对「起」标记。"
        else:
            note = "仅匹配到 1 个打卡点且未识别出蓝点旁地名，圆周位置可能偏差较大，建议在地图上点选起点。"
    if not note and rival is not None:
        gap = rival.score - best.score
        separation = math.dist(best.point, rival.point)
        if best.usable and rival.usable and gap < 12.0:
            if separation <= 120.0:
                note = (f"两组距离的镜像解只差 {separation:.0f} 米，已取离路更近的一处；"
                        "如果「起」标记不在你脚下，直接在地图上点一下覆盖。")
            else:
                note = (f"还有一个同样对得上距离的候选在 ({rival.point[0]:.0f}, {rival.point[1]:.0f})，"
                        "已按「在校内、离路近」取了这一处；如果明显不对，在地图上点一下覆盖即可。")
        elif best.blocked == "水域":
            note = "解出的位置落在水域里，请在地图上点选真实起点。"
    if not note and best.error > 60:
        note = (f"路网里这几个打卡点只有近似位置，距离对不上 {best.error:.0f} 米，"
                "算出的起点可能偏几十米，请在地图上核对「起」标记。")
    return Fix(best.point, f"{len(known)} 组距离", best.error, note,
               rival.point if rival else None, scored)


def matches(pairs, stations):
    """How many listed names map onto known map positions."""
    return sum(1 for name, _ in pairs if cp_reader.resolve(stations, name) is not None)


def read_and_resolve(labels, stations, *, inside=None, road=None, blocked=None, last=None, screen=None):
    if screen is None:
        # One screenshot + one OCR pass feeds both distances and the map POI anchors.
        from phone_screen import capture_usb_screen

        screen = capture_usb_screen()
    lookup_labels = cp_reader.merge_labels(labels)
    lookup_stations = cp_reader.merge_labels(stations)
    ocr_result = _ocr_screen(screen)
    size, _boxes = ocr_result
    pairs, unmatched, ocr_result = _screen_distances(lookup_labels, screen=screen, ocr_result=ocr_result)
    anchors = map_anchors(lookup_labels, screen=screen, ocr_result=ocr_result)
    anchor = anchors[0] if anchors else None
    fix = resolve(
        pairs,
        lookup_stations,
        inside=inside,
        road=road,
        blocked=blocked,
        last=last,
        anchor=anchor,
        anchors=anchors,
        img_width=size[0],
    )
    matched_count = matches(pairs, lookup_stations)
    fix.method = f"{matched_count} 个打卡点的距离" if matched_count else fix.method
    extra = ["读数：" + "、".join(f"{reader.flatten(name)} {metres:.0f} 米" for name, metres in pairs)]
    if unmatched:
        extra.append("未识别：" + "、".join(unmatched))
    if anchor is not None:
        extra.append(f"地图蓝点旁：「{anchor[1]}」（{math.dist(fix.point, anchor[0]):.0f} 米外）")
    fix.note = (fix.note + " " if fix.note else "") + "；".join(extra)
    return fix


def main() -> int:
    import json
    import real_run_sim as bridge

    here = Path(__file__).resolve().parent
    data = json.loads((here / "campus.json").read_text(encoding="utf-8"))
    site = bridge.Site(data)
    stations = {name: tuple(point) for name, point in data["labels"]}
    screen = Path(sys.argv[1]).read_bytes() if len(sys.argv) > 1 else None
    try:
        fix = read_and_resolve(
            stations, stations,
            inside=site.inside, road=site.road, blocked=site.blocked,
            screen=screen,
        )
    except Exception as error:
        print("读不到起点：", error)
        return 1
    print("位置", tuple(round(value, 1) for value in fix.point), "方式", fix.method, "残差", round(fix.residual, 1))
    for candidate in fix.candidates[:5]:
        print("  候选", tuple(round(value, 1) for value in candidate.point),
              "分", round(candidate.score, 1), "校内" if candidate.inside else "校外",
              "离路", round(candidate.road, 1), candidate.blocked or "")
    print("说明", fix.note)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
