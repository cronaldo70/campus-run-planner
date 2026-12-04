"""Regenerate campus.json's label table from every named OSM feature inside campus.

步道乐跑 picks its checkpoints from a wide pool (人文楼东侧, 行政楼, 艺术楼, 理工C楼,
蕙园3栋 …).  The hand-picked 15 labels in campus.json cover only a fraction of them,
so anything else came back as "read but unmapped".

This script:
  * parses work/campus.osm, keeps named *area* features (buildings, dorms, sports,
    canteens, gates …) and drops roads / railways / huge land parcels;
  * keeps only features inside the campus ring (with a small margin);
  * emits the centroid plus 东/西/南/北侧 (and 东门/西门/南门/北门) variants for
    anything big enough to have sides;
  * snaps each candidate to the nearest walkable road so the runner can actually
    reach it, dropping points that are too far from any road;
  * merges with the existing labels (existing names win) and rewrites campus.json.
"""

from __future__ import annotations

import json
import math
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OSM = ROOT / "work" / "campus.osm"
TARGET = ROOT / "outputs" / "real-run-planner" / "campus.json"

LAT, LON = 31.769, 117.179
MPD = 111195.0
XF = MPD * math.cos(math.radians(LAT))

# Feature kinds worth turning into a checkpoint.  Anything else (roads, rails,
# waterways, land parcels) is skipped.
AREA_TYPES = {
    "university", "college", "school", "kindergarten", "dormitory", "house",
    "yes", "hospital", "pitch", "cafe", "hotel", "public_bath", "pavilion",
    "sports_centre", "stadium", "canteen", "library", "office", "retail",
    "square", "gate", "shower", "restaurant", "post_office",
}
NODE_TYPES = {"public_bath", "cafe", "books", "copyshop", "telecommunication", "hospital", "restaurant"}
WATER_LANDMARKS = {"鹅池"}
SKIP_NAMES = {
    "安大磬苑校区", "中国（安徽）自由贸易试验区合肥片区", "世茂翡翠首府", "东湖高新合肥创新中心",
    "禹洲·翡翠湖郡", "绿城翡翠湖玫瑰园(南区)", "翡翠云璟", "高校三创园",
    "翡翠湖迎宾馆", "九龙路", "集贤路", "集贤路辅路", "容成路", "姜家湖路",
    "城东湖路", "紫云路", "翡翠路", "繁华大道", "幸福大街", "独秀大道", "环翠路",
    "至坚路", "至诚大道", "汤口路", "九龙", "九龙园", "京港高速线", "合肥轨道交通3号线",
    "金源热电厂专用线", "肥西-众兴", "古埂河", "翡翠湖", "安徽大学(磬苑校区)",
}
# Compound OSM names -> extra standalone names students / the app actually use.
SPLIT_ALIASES = {
    "社科A、B楼": ("社科A楼", "社科B楼", "社科AB楼", "社科楼"),
    "社科C、D楼": ("社科C楼", "社科D楼", "社科CD楼"),
    "适之楼（大学生活动中心）": ("适之楼", "大学生活动中心", "学生活动中心", "大活"),
    "餐饮部基建处": ("餐饮部", "基建处"),
}
# Verified on-campus POIs visible in AMap screenshots (work/shot-*.png, now-live2.png,
# phone_now.png, work/records/record2.png) that OSM does not name separately.
EXTRA_POIS = (
    ("名人景观墙碑记", (100.0, 22.0)),
    ("名人景观墙", (100.0, 22.0)),
    ("文创中心", (-330.0, 48.0)),
    ("后勤服务中心", (-265.0, 345.0)),
    ("新闻传播学院", (200.0, -265.0)),
    ("法学院", (327.0, -344.0)),
    ("社会与政治学院", (291.0, -399.0)),
    ("管理学院", (310.0, -400.0)),
    ("人工智能学院", (443.0, -978.0)),
    ("物质科学与信息技术研究院", (225.0, 608.0)),
)
# Unnamed on-campus sports pitches in OSM with verified positions.
UNNAMED_WAY_NAMES = {
    "1501688894": ("南体育场", "南足球场", "南操场"),
    "486266647": ("北篮球场",),
    "486266806": ("北篮球场",),
}
MAX_SPAN = 420.0          # metres; anything longer is a road or a land parcel
SIDE_MIN_SPAN = 25.0      # only emit 东侧/西侧/… for buildings this wide
SNAP_LIMIT = 75.0         # a checkpoint farther than this from any road is useless
PATH_NEAREST = 2.0        # keep road preference aligned with pedestrian_routes.Network

DIRECTIONS = ("东", "西", "南", "北")


def project(lat, lon):
    return ((lon - LON) * XF, (lat - LAT) * MPD)


def ring_contains(points, p, boundary=True):
    """Ray casting, same convention as pedestrian_routes.Ring.contains."""
    x, y = p
    inside = False
    for a, b in zip(points, points[1:]):
        if (a[1] > y) != (b[1] > y) and x < a[0] + (y - a[1]) * (b[0] - a[0]) / (b[1] - a[1]):
            inside = not inside
    return inside


def _feature_names(tags, way_id=None):
    names = []
    name = (tags.get("name:zh") or tags.get("name") or "").strip()
    if name and name not in SKIP_NAMES:
        names.append(name)
        names.extend(SPLIT_ALIASES.get(name, ()))
    dept = (tags.get("department") or "").strip()
    if dept:
        dept = dept.removeprefix("zh::").strip()
        if dept and dept not in names and dept not in SKIP_NAMES:
            names.append(dept)
    if way_id in UNNAMED_WAY_NAMES:
        for extra in UNNAMED_WAY_NAMES[way_id]:
            if extra not in names:
                names.append(extra)
    return names


def load_features():
    tree = ET.parse(OSM)
    root = tree.getroot()
    nodes = {}
    features = []
    for node in root.findall("node"):
        lat, lon = float(node.get("lat")), float(node.get("lon"))
        pt = project(lat, lon)
        nodes[node.get("id")] = (lat, lon)
        tags = {t.get("k"): t.get("v") for t in node.findall("tag")}
        name = (tags.get("name:zh") or tags.get("name") or "").strip()
        kind = tags.get("amenity") or tags.get("shop") or tags.get("barrier") or ""
        if name and name not in SKIP_NAMES and kind in NODE_TYPES:
            features.append({"name": name, "points": [pt], "span": 0.0, "kind": kind})

    way_points = {}
    for way in root.findall("way"):
        wid = way.get("id")
        tags = {t.get("k"): t.get("v") for t in way.findall("tag")}
        pts = []
        for nd in way.findall("nd"):
            ref = nd.get("ref")
            if ref in nodes:
                lat, lon = nodes[ref]
                pts.append(project(lat, lon))
        if pts:
            way_points[wid] = pts
        names = _feature_names(tags, wid)
        if not names or len(pts) < 2:
            continue
        kind = (tags.get("building") or tags.get("amenity") or tags.get("leisure")
                or tags.get("place") or tags.get("barrier") or "")
        is_water_landmark = tags.get("natural") == "water" and any(n in WATER_LANDMARKS for n in names)
        if kind not in AREA_TYPES and not is_water_landmark and wid not in UNNAMED_WAY_NAMES:
            continue
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        span = max(max(xs) - min(xs), max(ys) - min(ys))
        if span > MAX_SPAN:
            continue
        for fname in names:
            features.append({"name": fname, "points": pts, "span": span, "kind": kind or "water"})

    for rel in root.findall("relation"):
        tags = {t.get("k"): t.get("v") for t in rel.findall("tag")}
        if tags.get("type") != "multipolygon":
            continue
        names = _feature_names(tags)
        kind = tags.get("building") or tags.get("amenity") or tags.get("leisure") or ""
        if not names or kind not in AREA_TYPES:
            continue
        pts = []
        for member in rel.findall("member"):
            if member.get("type") == "way" and member.get("ref") in way_points:
                pts.extend(way_points[member.get("ref")])
        if len(pts) < 3:
            continue
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        span = max(max(xs) - min(xs), max(ys) - min(ys))
        if span > MAX_SPAN:
            continue
        for fname in names:
            features.append({"name": fname, "points": pts, "span": span, "kind": kind})

    for name, pt in EXTRA_POIS:
        features.append({"name": name, "points": [pt], "span": 0.0, "kind": "poi"})
    return features


def candidates(feature):
    """Centroid plus direction variants, as local-metre points."""
    pts = feature["points"]
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    cx, cy = sum(xs) / len(xs), sum(ys) / len(ys)
    out = [(feature["name"], (cx, cy))]
    if feature["span"] >= SIDE_MIN_SPAN and feature["kind"] != "gate":
        east, west = max(xs), min(xs)
        north, south = max(ys), min(ys)
        out += [
            (f"{feature['name']}东侧", (east, cy)),
            (f"{feature['name']}西侧", (west, cy)),
            (f"{feature['name']}南侧", (cx, south)),
            (f"{feature['name']}北侧", (cx, north)),
            (f"{feature['name']}东门", (east, cy)),
            (f"{feature['name']}西门", (west, cy)),
            (f"{feature['name']}南门", (cx, south)),
            (f"{feature['name']}北门", (cx, north)),
        ]
    return out


def nearest_clear(network, rings, point, limit):
    """Nearest walkable edge position that is not inside a building or the water."""
    best = None
    for edge, segment in network.segments.items():
        if segment.reason or edge in network.closed:
            continue
        a, b = network.nodes[edge[0]], network.nodes[edge[1]]
        ax, ay = a
        dx, dy = b[0] - ax, b[1] - ay
        d2 = dx * dx + dy * dy
        t = 0.0 if d2 == 0 else max(0.0, min(1.0, ((point[0] - ax) * dx + (point[1] - ay) * dy) / d2))
        snapped = (ax + dx * t, ay + dy * t)
        offset = math.dist(point, snapped)
        if offset > limit:
            continue
        if any(ring_contains(ring, snapped) for ring in rings):
            continue
        rank = offset * (1.0 if segment.style == "road" else PATH_NEAREST)
        if best is None or rank < best[0]:
            best = (rank, snapped, offset)
    return (best[2], best[1]) if best is not None else None


def main():
    import sys

    sys.path.insert(0, str(ROOT / "outputs" / "real-run-planner"))
    from pedestrian_routes import Network  # noqa: E402

    data = json.loads(TARGET.read_text(encoding="utf-8"))
    network = Network(data, campus_only=True)
    campus = data["campus"]
    blockers = [outer for kind, outer, holes in data["areas"] if kind in {"building", "water"}]

    features = load_features()
    print(f"named area/node/relation features: {len(features)}")

    labels: dict[str, tuple[float, float]] = {}
    skipped_outside = skipped_far = 0
    for feature in features:
        cands = candidates(feature)
        feature_snapped: dict[str, tuple[float, float]] = {}
        for name, point in cands:
            if not any(ring_contains(ring, point) for ring in campus):
                skipped_outside += 1
                continue
            found = nearest_clear(network, blockers, point, SNAP_LIMIT)
            if found is None:
                skipped_far += 1
                continue
            feature_snapped[name] = found[1]
            labels.setdefault(name, found[1])
        # Large sports fields (e.g. 110x130 m) can have centroids > SNAP_LIMIT from
        # perimeter roads while their side/gate points snap cleanly; fall back to the
        # closest snapped side so the base name itself is still resolvable.
        base_name, base_pt = cands[0]
        if base_name not in feature_snapped and feature_snapped:
            best_pt = min(feature_snapped.values(), key=lambda pt: math.dist(pt, base_pt))
            labels.setdefault(base_name, best_pt)

    existing = {name: tuple(point) for name, point in data["labels"]}
    resnapped = 0
    cleaned_existing = {}
    for name, pt in existing.items():
        blocked = any(ring_contains(ring, pt) for ring in blockers)
        near = network.nearest(pt)
        far = near is None or near.offset > 35.0
        if blocked or far:
            found = nearest_clear(network, blockers, pt, SNAP_LIMIT)
            if found is not None:
                cleaned_existing[name] = found[1]
                resnapped += 1
                continue
        cleaned_existing[name] = pt

    added = {name: pt for name, pt in labels.items() if name not in cleaned_existing}
    merged = dict(cleaned_existing)
    merged.update(added)

    print(f"existing labels: {len(existing)} (re-snapped blocked/far: {resnapped})")
    print(f"generated (snapped): {len(labels)}  added: {len(added)}  total: {len(merged)}")
    print(f"skipped outside campus: {skipped_outside}, too far from road: {skipped_far}")

    backup = TARGET.with_suffix(".json.bak")
    if not backup.exists():
        shutil.copy2(TARGET, backup)
    data["labels"] = sorted(
        ([name, [round(x, 2), round(y, 2)]] for name, (x, y) in merged.items()),
        key=lambda item: item[0],
    )
    TARGET.write_text(
        json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
    )
    print(f"wrote {TARGET} ({TARGET.stat().st_size} bytes)")

    # Show what a few interesting names resolved to.
    for probe in ("人文楼", "人文楼东侧", "行政楼", "艺术楼", "理工C楼", "蕙园3栋",
                  "文典阁西门", "鸣磬广场", "杏坛广场", "东门", "北门", "梧桐园",
                  "鹅池", "社科A楼", "适之楼", "大学生活动中心", "名人景观墙碑记",
                  "计算机科学与技术学院", "法学院", "北篮球场", "南体育场"):
        point = merged.get(probe)
        print(f"  {probe}: {'missing' if point is None else f'({point[0]:.1f}, {point[1]:.1f})'}")


if __name__ == "__main__":
    main()