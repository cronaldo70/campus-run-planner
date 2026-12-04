"""Read the checkpoint list off the running app screen and locate the phone on campus.

The app shows every checkpoint it wants plus a "距你 N 米" distance. A USB
screenshot plus the OCR engine that ships with Windows turns that into numbers:
the names pick the road-network label, and three or more distances triangulate
where the phone actually stands, so the planner can start the run where the
runner is instead of at a hand-picked pin.

No credentials, no reverse engineering of the app: only what is already on the
screen.
"""

from __future__ import annotations

import difflib
import json
import math
import re
import subprocess
import sys
import tempfile
from pathlib import Path

Point = tuple[float, float]

# How far from a checkpoint the app still accepts a punch.
PUNCH_RADIUS = 50.0

OCR_SCRIPT = r"""
param([string]$Path, [string]$Out)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, [type]$type) {
    $task = $asTask.MakeGenericMethod($type).Invoke($null, @($op))
    $task.Wait(-1) | Out-Null
    $task.Result
}
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType = WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Media.Ocr, ContentType = WindowsRuntime] | Out-Null
[Windows.Globalization.Language, Windows.Globalization, ContentType = WindowsRuntime] | Out-Null
$fs = [System.IO.File]::OpenRead($Path)
try {
    $stream = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($fs)
    $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $language = New-Object Windows.Globalization.Language 'zh-Hans-CN'
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($language)
    if ($null -eq $engine) { $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages() }
    if ($null -eq $engine) { Write-Output 'NO_ENGINE'; exit 2 }
    $result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    $builder = New-Object System.Text.StringBuilder
    [void]$builder.AppendLine(("SIZE`t{0}`t{1}" -f $bitmap.PixelWidth, $bitmap.PixelHeight))
    foreach ($line in $result.Lines) {
        $minX = 1e9; $minY = 1e9; $maxX = 0.0; $maxY = 0.0
        foreach ($w in $line.Words) {
            $r = $w.BoundingRect
            if ($r.X -lt $minX) { $minX = $r.X }
            if ($r.Y -lt $minY) { $minY = $r.Y }
            if ($r.X + $r.Width -gt $maxX) { $maxX = $r.X + $r.Width }
            if ($r.Y + $r.Height -gt $maxY) { $maxY = $r.Y + $r.Height }
        }
        if ($minX -gt $maxX) { $minX = 0; $minY = 0; $maxX = 0; $maxY = 0 }
        $clean = ($line.Text -replace "[\r\n\t]+", " ").Trim()
        if ($clean) {
            [void]$builder.AppendLine(("LINE`t{0:F1}`t{1:F1}`t{2:F1}`t{3:F1}`t{4}" -f $minX, $minY, $maxX, $maxY, $clean))
        }
    }
    [System.IO.File]::WriteAllText($Out, $builder.ToString(), (New-Object System.Text.UTF8Encoding $false))
} finally {
    $fs.Dispose()
}
"""

DISTANCE = re.compile(r"(\d+(?:\.\d+)?)\s*(公里|千米|km|KM|米|m|M)")
# OCR occasionally misreads 米 as 来/木 right after 「距你 N」.
DISTANCE_LOOSE = re.compile(r"距[你离]?\s*(\d+(?:\.\d+)?)\s*(公里|千米|km|KM|米|m|M|来|木)")
DISTANCE_TAIL = re.compile(r"[（(]?\s*距[你离]?.*$")
STATUS_WORDS = re.compile(r"(未打卡|已打卡|自由打卡|顺序打卡)")
# Leading bullet icon (◉) on a checkpoint row is routinely read as 0/O/Q/D/G/●.
LEADING_ICON = re.compile(r"^[0-9OoQqDdGgCc@●◎○•·\-_]+(?=[\u4e00-\u9fff])")
# Words that belong to the run-record page, never to a checkpoint row.
RECORD_WORDS = ("里程", "用时", "配速", "成绩", "记录", "上传", "跑区", "分钟")
LIST_HEADERS = ("自由打卡", "顺序打卡")
LIST_BUTTONS = ("开始乐跑", "长按暂停", "继续乐跑", "结束乐跑", "长按结束")


def flatten(text: str) -> str:
    """Drop OCR spacing and repair the decimal point OCR reads as a middle dot."""
    text = re.sub(r"\s+", "", text)
    return re.sub(r"(?<=\d)[·．。](?=\d)", ".", text)


def clean_checkpoint_name(raw_text: str) -> str:
    """Strip distance tails, status words, empty brackets and leading bullet icons.

    Preserves internal digits and letters such as 蕙园3栋, 理工C楼, 社科A楼.
    """
    text = flatten(raw_text.strip())
    text = DISTANCE_TAIL.sub("", text)
    text = DISTANCE.sub("", text)
    text = STATUS_WORDS.sub("", text)
    text = re.sub(r"[（(]\s*[）)]", "", text)
    text = re.sub(r"^[^\u4e00-\u9fffA-Za-z0-9]+", "", text)
    text = LEADING_ICON.sub("", text)
    text = re.sub(r"[（(]\s*[）)]", "", text)
    return text.strip("（）()。,，:：·•/% ")


def extract_distance(text: str) -> float | None:
    """Return distance in metres from a flattened OCR line, or None."""
    flat = flatten(text)
    found = DISTANCE.search(flat) or DISTANCE_LOOSE.search(flat)
    if not found:
        return None
    metres = float(found.group(1))
    unit = found.group(2)
    if unit in ("公里", "千米", "km", "KM"):
        metres *= 1000.0
    return metres


def normalise(text: str) -> str:
    """Fold OCR spacing and drop the qualifiers that make the same place differ."""
    text = flatten(text)
    for prefix in ("安徽大学磬苑校区", "安徽大学(磬苑校区)", "安徽大学（磬苑校区）",
                   "安大磬苑校区", "磬苑校区", "安徽大学", "安大"):
        if text.startswith(prefix) and len(text) > len(prefix):
            text = text[len(prefix):]
    for suffix in ("西北门", "东北门", "西南门", "东南门", "西门", "东门", "南门", "北门",
                   "西北侧", "东北侧", "西南侧", "东南侧", "西侧", "东侧", "南侧", "北侧",
                   "校区", "广场", "餐厅", "食堂", "宿舍", "教学楼", "操场"):
        if len(text) > len(suffix) + 1:
            text = text.replace(suffix, "")
    return text


def _sort_boxes(boxes: list[tuple[float, float, float, float, str]]) -> list[tuple[float, float, float, float, str]]:
    """Order OCR boxes top-to-bottom, left-to-right within the same visual row."""
    if not boxes:
        return []
    by_y = sorted(boxes, key=lambda item: ((item[1] + item[3]) * 0.5, item[0]))
    rows: list[list[tuple[float, float, float, float, str]]] = []
    for box in by_y:
        cy = (box[1] + box[3]) * 0.5
        h = max(12.0, box[3] - box[1])
        placed = False
        if rows:
            last = rows[-1]
            row_cy = sum((item[1] + item[3]) * 0.5 for item in last) / len(last)
            row_h = max(12.0, min(item[3] - item[1] for item in last))
            if abs(cy - row_cy) <= max(12.0, 0.5 * min(h, row_h)):
                last.append(box)
                placed = True
        if not placed:
            rows.append([box])
    ordered: list[tuple[float, float, float, float, str]] = []
    for row in rows:
        row.sort(key=lambda item: item[0])
        ordered.extend(row)
    return ordered


def group_rows(
    boxes: list[tuple[float, float, float, float, str]],
    *,
    min_y: float | None = None,
    max_y: float | None = None,
) -> list[tuple[float, float, float, float, str]]:
    """Merge OCR fragments sitting on the same horizontal row into single lines."""
    filtered = []
    for box in boxes:
        cy = (box[1] + box[3]) * 0.5
        if min_y is not None and cy < min_y:
            continue
        if max_y is not None and cy > max_y:
            continue
        filtered.append(box)
    if not filtered:
        return []
    by_y = sorted(filtered, key=lambda item: ((item[1] + item[3]) * 0.5, item[0]))
    clusters: list[list[tuple[float, float, float, float, str]]] = []
    for box in by_y:
        cy = (box[1] + box[3]) * 0.5
        h = max(14.0, box[3] - box[1])
        if clusters:
            last = clusters[-1]
            row_cy = sum((item[1] + item[3]) * 0.5 for item in last) / len(last)
            row_h = max(14.0, min(item[3] - item[1] for item in last))
            if abs(cy - row_cy) <= max(14.0, 0.55 * min(h, row_h)):
                last.append(box)
                continue
        clusters.append([box])
    merged = []
    for cluster in clusters:
        cluster.sort(key=lambda item: item[0])
        x0 = min(item[0] for item in cluster)
        y0 = min(item[1] for item in cluster)
        x1 = max(item[2] for item in cluster)
        y1 = max(item[3] for item in cluster)
        text = " ".join(item[4] for item in cluster)
        merged.append((x0, y0, x1, y1, text))
    return merged


def ocr_boxes(path) -> tuple[tuple[int, int], list[tuple[float, float, float, float, str]]]:
    """Return ((width, height), [(x0, y0, x1, y1, text)]) sorted in reading order."""
    with tempfile.TemporaryDirectory(prefix="campus-run-ocr-") as temp:
        folder = Path(temp)
        script = folder / "ocr.ps1"
        script.write_text(OCR_SCRIPT, encoding="utf-8-sig")
        destination = folder / "lines.txt"
        try:
            result = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
                 str(path), str(destination)],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                timeout=45,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError("OCR 45 秒没有返回，先关掉多余的窗口再试一次。") from None
        if result.returncode == 2:
            raise RuntimeError("这台电脑没有可用的 OCR 语言包，请在「设置 → 时间和语言」里安装中文识别。")
        if result.returncode or not destination.is_file():
            raise RuntimeError(f"OCR 失败：{(result.stderr or '').strip()[:200]}")
        text = destination.read_text(encoding="utf-8")
    size = (0, 0)
    boxes: list[tuple[float, float, float, float, str]] = []
    for row in text.splitlines():
        if not row.strip():
            continue
        parts = row.split("\t")
        if parts[0] == "SIZE" and len(parts) >= 3:
            size = (int(float(parts[1])), int(float(parts[2])))
        elif parts[0] == "LINE" and len(parts) >= 6:
            boxes.append((float(parts[1]), float(parts[2]), float(parts[3]), float(parts[4]), parts[5].strip()))
        else:
            boxes.append((0.0, len(boxes) * 10.0, 0.0, len(boxes) * 10.0 + 10.0, row.strip()))
    return size, _sort_boxes(boxes)


def ocr_lines(path) -> list[tuple[int, int, str]]:
    """[(x, y, text)] from the Windows OCR engine in top-to-bottom reading order."""
    _size, boxes = ocr_boxes(path)
    return [(int(round(x0)), int(round(y0)), text) for x0, y0, _x1, _y1, text in boxes]


def parse(lines: list[tuple[int, int, str]]) -> list[tuple[str, float]]:
    """Pull (checkpoint name, metres) pairs out of the OCR lines.

    The app puts the name and its distance on one line, but OCR sometimes splits
    them; a name on its own line adopts the distance that follows it.
    """
    has_header = any(any(h in flatten(raw) for h in LIST_HEADERS) for _, _, raw in lines)
    in_list = not has_header
    found: list[tuple[str, float]] = []
    pending: str | None = None
    for _x, _y, raw in lines:
        text = flatten(raw.strip())
        if not text:
            continue
        if any(h in text for h in LIST_HEADERS):
            in_list = True
            pending = None
            continue
        if in_list and (any(btn in text for btn in LIST_BUTTONS) or text in {"继续", "结束"}):
            break
        # The record page also prints "里程 2.51 km" — those are results, not pins.
        if any(word in text for word in RECORD_WORDS):
            continue
        metres = extract_distance(text)
        # Even if OCR missed the header line, a "距你 N 米" line is proof we entered the list.
        if not in_list:
            if metres is not None and ("距你" in text or "距离" in text):
                in_list = True
            else:
                continue
        name = clean_checkpoint_name(text)
        if metres is not None:
            # A checkpoint row always reads "（距你 N 米）"; anything else that
            # happens to contain a number is not a pin.
            if "距你" not in text and "距离" not in text and not re.search(r"[\u4e00-\u9fff]{2,}", name):
                continue
            if name and re.search(r"[\u4e00-\u9fff]", name):
                found.append((name, metres))
                pending = None
            elif pending:
                found.append((pending, metres))
                pending = None
            continue
        if len(name) >= 2 and re.search(r"[\u4e00-\u9fff]", name) and not text.startswith(("可自行安排", "本跑区", "请按顺序")):
            pending = name
    return found


# 步道乐跑 does not use OSM names. It calls the stadium 体育馆, and 大门 means its
# south gate. Checked against the live list on 2026-11-25: the phone stood 41.7 m
# from 榴园, the app printed 体育馆大门 317 米 / 文典阁西门 378 米, and only the pair
# (主体育场南门, 文典阁西门) intersects there — the 磬苑体育馆* candidates are 270 m
# off and produce no intersection at all. Fuzzy matching alone would have picked
# 磬苑体育馆东门 and thrown the fix 600 m away.
APP_ALIASES = {
    "体育馆大门": "主体育场南门",
    "体育场大门": "主体育场南门",
    "体育馆正门": "主体育场南门",
    "体育场正门": "主体育场南门",
    "北体大门": "主体育场南门",
    "北体南门": "主体育场南门",
    "北体育场大门": "主体育场南门",
    "北体育场南门": "主体育场南门",
    "体育馆": "主体育场",
    "体育场": "主体育场",
    "北体": "主体育场",
    "北体育场": "主体育场",
    "操场": "主体育场",
    "田径场": "主体育场",
    "主操场": "主体育场",
    "图书馆": "文典阁",
    "图书馆西门": "文典阁西门",
    "图书馆东门": "文典阁东门",
    "图书馆南门": "文典阁南门",
    "图书馆北门": "文典阁北门",
    "大学生活动中心": "适之楼（大学生活动中心）",
    "学生活动中心": "适之楼（大学生活动中心）",
    "适之楼": "适之楼（大学生活动中心）",
    "大活": "适之楼（大学生活动中心）",
    "榴园食堂": "榴园餐厅",
    "桔园食堂": "桔园餐厅",
    "橘园食堂": "桔园餐厅",
    "橘园餐厅": "桔园餐厅",
    "橘园": "桔园",
    "梅园食堂": "梅园餐厅",
    "桂园食堂": "桂园餐厅",
    "研究生食堂": "研究生餐厅",
    "梧桐园餐厅": "梧桐园食堂",
    "天鹅湖": "鹅池",
    "社科A楼": "社科A、B楼",
    "社科B楼": "社科A、B楼",
    "社科AB楼": "社科A、B楼",
    "社科C楼": "社科C、D楼",
    "社科D楼": "社科C、D楼",
    "社科CD楼": "社科C、D楼",
    "社科楼": "社科A、B楼",
    "安大西门": "西门",
    "磬苑西门": "西门",
    "安大东门": "东门",
    "磬苑东门": "东门",
    "安大北门": "北门",
    "磬苑北门": "北门",
    "篮球场": "南篮球场",
    "排球场": "南排球场",
    "网球场": "南网球场",
}


def _code_tokens(text: str) -> tuple[str, ...]:
    """Extract digits/Latin codes (e.g. 3 in 蕙园3栋, C in 理工C楼) to prevent cross-matching."""
    return tuple(re.findall(r"[A-Za-z]+|\d+", text.upper()))


def match(names, labels: dict[str, Point], threshold: float = 0.55) -> dict[str, str]:
    """Map OCR spellings onto the road-network labels."""
    table = {key: normalise(key) for key in labels}
    pairs: dict[str, str] = {}
    for name in names:
        clean = clean_checkpoint_name(name) or flatten(name)
        want = normalise(clean)
        # Exact names win outright: normalise() drops 西门/南门…, so without this
        # 文典阁西门 ties with 文典阁 and loses to whichever comes first in the dict
        # (340 m away — verified 2026-11-25).
        if clean in labels:
            pairs[name] = clean
            continue
        if name in labels:
            pairs[name] = name
            continue
        alias = APP_ALIASES.get(clean) or APP_ALIASES.get(name.strip()) or APP_ALIASES.get(want)
        if alias and alias in labels:
            pairs[name] = alias
            continue
        want_codes = _code_tokens(clean)
        best, best_score = None, 0.0
        for key, folded in table.items():
            if not folded or not want:
                continue
            key_codes = _code_tokens(key)
            if want_codes and key_codes and want_codes != key_codes:
                continue
            score = difflib.SequenceMatcher(None, want, folded).ratio()
            if len(folded) >= 2 and len(want) >= 2 and (folded in want or want in folded):
                overlap = min(len(folded), len(want)) / max(len(folded), len(want))
                if overlap >= 0.5:
                    score = max(score, 0.72 + 0.15 * overlap)
            if score > best_score:
                best, best_score = key, score
        if best and best_score >= threshold:
            pairs[name] = best
    return pairs


def locate(observations: list[tuple[Point, float]], guess: Point | None = None,
           iterations: int = 80) -> Point:
    """Least squares position from distances to known points (Gauss-Newton).

    Two distances leave one degree of freedom, and today's screen often only
    shows two checkpoints, so a small ridge term pulls the solution toward the
    middle of the known points instead of letting it run off to infinity.
    """
    if len(observations) < 2:
        raise ValueError("至少需要两个打卡点的距离才能定位，请让页面完整显示打卡点后重试。")
    if guess is None:
        guess = (sum(p[0] for p, _ in observations) / len(observations),
                 sum(p[1] for p, _ in observations) / len(observations))
    prior = guess
    ridge = 0.0 if len(observations) >= 3 else 0.08
    x, y = guess
    for _ in range(iterations):
        jtj = [[0.0, 0.0], [0.0, 0.0]]
        jtr = [0.0, 0.0]
        for (px, py), distance in observations:
            dx, dy = x - px, y - py
            span = math.hypot(dx, dy) or 1e-6
            residual = span - distance
            jacobian = (dx / span, dy / span)
            for row in range(2):
                for column in range(2):
                    jtj[row][column] += jacobian[row] * jacobian[column]
                jtr[row] += jacobian[row] * residual
        jtj[0][0] += ridge
        jtj[1][1] += ridge
        jtr[0] += ridge * (x - prior[0])
        jtr[1] += ridge * (y - prior[1])
        determinant = jtj[0][0] * jtj[1][1] - jtj[0][1] * jtj[1][0]
        if abs(determinant) < 1e-12:
            break
        step_x = (jtj[1][1] * jtr[0] - jtj[0][1] * jtr[1]) / determinant
        step_y = (jtj[0][0] * jtr[1] - jtj[1][0] * jtr[0]) / determinant
        damping = 0.6
        x -= step_x * damping
        y -= step_y * damping
        if math.hypot(step_x, step_y) < 0.05:
            break
    return (x, y)


def read_screen(labels: dict[str, Point], screen: bytes | None = None) -> dict:
    """OCR the app screen and return checkpoints, position estimate and warnings."""
    if screen is None:
        from phone_screen import capture_usb_screen

        screen = capture_usb_screen()
    with tempfile.TemporaryDirectory(prefix="campus-run-ocr-") as folder:
        shot = Path(folder) / "screen.png"
        shot.write_bytes(screen)
        lines = ocr_lines(shot)
    found = parse(lines)
    flat = flatten("".join(text for _x, _y, text in lines))
    if not found:
        if "开始乐跑" in flat:
            raise RuntimeError("屏幕上还没有打卡点列表：先在地图上等下打卡点加载出来。")
        raise RuntimeError("这不是打卡点页面（看起来是记录页/首页），请回到「乐跑」页再读取。")
    pairs = match([name for name, _ in found], labels)
    checkpoints, observations, unmatched, others = [], [], [], []
    for name, metres in found:
        key = pairs.get(name)
        if key is None:
            unmatched.append(name)
            others.append({"ocr": name, "metres": metres})
            continue
        point = labels[key]
        checkpoints.append({"name": key, "ocr": name, "metres": metres, "point": point})
        if metres <= 900:
            observations.append((point, metres))
    result = {
        "checkpoints": checkpoints,
        "unmatched": unmatched,
        "others": others,
        "position": None,
        "position_error": None,
        "warnings": [],
        "text": "\n".join(text for _x, _y, text in lines),
        "running": False,
    }
    result["running"] = ("开始乐跑" not in flat) and ("用时" in flat)
    if len(observations) >= 2:
        position = locate(observations)
        residuals = [abs(math.dist(position, point) - metres) for point, metres in observations]
        result["position"] = position
        result["position_error"] = max(residuals)
        if len(observations) == 2:
            result["warnings"].append(
                "今天只有两个打卡点，位置是按两条距离估算的（误差可能上百米）；路线仍会按 50 米内经过全部打卡点。")
        if max(residuals) > 150:
            result["warnings"].append(f"定位残差 {max(residuals):.0f} 米偏大，可能有个打卡点识别错了；建议在地图上点一下起点。")
    else:
        result["warnings"].append("能用于定位的打卡点不足两个，起点请在地图上手动点选。")
    if unmatched:
        result["warnings"].append("没匹配到路网的名称：" + "、".join(unmatched))
    return result


def main() -> None:
    data = json.loads((Path(__file__).with_name("campus_map.json")).read_text(encoding="utf-8"))
    labels = {name: tuple(point) for name, point in data["labels"]}
    shot = None
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        shot = Path(sys.argv[1]).read_bytes()
    report = read_screen(labels, shot)
    print(f"打卡点 {len(report['checkpoints'])} 个：")
    for item in report["checkpoints"]:
        x, y = item["point"]
        print(f"  {item['name']:<8} 距你 {item['metres']:>6.0f} 米   ({x:.0f}, {y:.0f})   识别自「{item['ocr']}」")
    if report["position"]:
        print(f"当前位置约 ({report['position'][0]:.0f}, {report['position'][1]:.0f})，"
              f"最大残差 {report['position_error']:.0f} 米")
    for warning in report["warnings"]:
        print("! " + warning)
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
