import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse
import urllib.request

# 港台频道及常见台名关键词（频道名或 group-title 中匹配）
STRONG_KEYWORDS = [
    "TVB", "TVB1", "TVBJ1", "VIUTV", "HOY", "HOY TV", "HOY资讯台", "HOY国际财经台", "RTHK",
    "翡翠", "明珠", "無線", "无线", "港台", "香港台", "香港開電視", "香港开电视",
    "香港31", "香港32", "香港33", "香港34", "香港35", "香港C+",
    "有線", "有线", "NOW新聞", "NOW新闻", "NOW財經", "NOW财经",
    "鳳凰", "凤凰", "J2", "明珠台", "翡翠台", "黄金翡翠台", "华丽翡翠台",
    "港台電視", "港台电视", "港台31", "港台32", "港台33", "港台34", "港台35",
    "无线新闻台", "無線新聞台", "无线亚剧台", "无线功夫台", "无线千禧经典台", "无线星河台",
    "TVB PLUS", "亚洲剧台", "粵語片台", "粤语片台", "美亞電影", "美亚电影", "華語劇", "华语剧",
    "黄金华剧台", "有线赛马18台", "有线18", "凤凰中文", "凤凰资讯", "凤凰香港",
    "TVB星河", "TVB亚洲武侠", "TVB娱乐新闻台", "华丽翡翠台(硬字幕)", "翡翠台4K",
    "中天新闻", "中天新聞", "中天新闻台", "中天新聞台"
]

# 仅在频道名称/分组字段中按独立词匹配，避免误伤 URL 中的随机字母
WORD_KEYWORDS = ["HK"]

# 明显无关的常见干扰词（命中则直接剔除）
EXCLUDE_KEYWORDS = [
    "BUZAU", "ECUADOR", "4U TV", "ROZRYUKA", "FEVA TV",
    "NAVBHARAT", "UP NOW", "TIMES NOW",
    "CCTV", "卫视", "衛視", "台灣", "台湾", "东森", "TVBS", "民视", "三立", "华视", "中视"
]

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
HTTP_TIMEOUT = 15
FFPROBE_TIMEOUT = 10
MAX_WORKERS = 12


def fetch_text(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
        raw = resp.read()
    for enc in ("utf-8", "utf-8-sig", "gb18030", "latin1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return ""


def extract_channel_label(extinf: str) -> str:
    parts = extinf.split(",", 1)
    ch_name = parts[1].strip() if len(parts) > 1 else extinf
    group_match = re.search(r'group-title="([^"]*)"', extinf, flags=re.IGNORECASE)
    group_name = group_match.group(1) if group_match else ""
    return f"{group_name} {ch_name}".upper()


def matches_hk(extinf: str, url: str) -> bool:
    label = extract_channel_label(extinf)
    full_upper = f"{label} {url}".upper()

    if any(ex.upper() in full_upper for ex in EXCLUDE_KEYWORDS):
        return False

    if any(kw.upper() in label for kw in STRONG_KEYWORDS):
        return True

    for wk in WORD_KEYWORDS:
        if re.search(rf"(?<![A-Z0-9]){re.escape(wk.upper())}(?![A-Z0-9])", label):
            return True

    return False


def parse_playlist(content: str):
    lines = [line.strip() for line in content.splitlines() if line.strip()]
    entries = []
    current_extinf = None
    for line in lines:
        if line.startswith("#EXTINF:"):
            current_extinf = line
        elif line.startswith("#"):
            continue
        elif current_extinf:
            entries.append((current_extinf, line))
            current_extinf = None
        elif "," in line:
            name, url = line.rsplit(",", 1)
            name = name.strip()
            url = url.strip()
            if not name or "#genre#" in name.lower():
                continue
            if url.startswith(("http://", "https://", "rtmp://", "rtsp://")):
                entries.append((f"#EXTINF:-1,{name}", url))
    return entries


def check_stream(entry):
    extinf, url = entry
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https", "rtmp", "rtsp"):
        return None

    if parsed.scheme in ("http", "https"):
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": USER_AGENT, "Referer": f"{parsed.scheme}://{parsed.netloc}/"},
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
                status = getattr(resp, "status", 200)
                if status >= 400:
                    return None
        except Exception:
            return None

    cmd = [
        "ffprobe",
        "-v", "error",
        "-user_agent", USER_AGENT,
        "-headers", f"Referer: {parsed.scheme}://{parsed.netloc}/\r\n",
        "-analyzeduration", "3000000",
        "-probesize", "3000000",
        "-read_intervals", "%+2",
        "-show_streams",
        "-of", "default=noprint_wrappers=1",
        url,
    ]
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=FFPROBE_TIMEOUT,
        )
        if proc.returncode == 0 and ("codec_type=video" in proc.stdout or "codec_type=audio" in proc.stdout):
            return (extinf, url)
    except Exception:
        return None
    return None


def main():
    sources_file = "sources.txt"
    if not os.path.exists(sources_file):
        raise FileNotFoundError("Missing sources.txt")

    with open(sources_file, "r", encoding="utf-8") as f:
        urls = [
            line.strip() for line in f
            if line.strip() and not line.strip().startswith("#")
        ]

    seen_urls = set()
    candidates = []

    for src in urls:
        try:
            text = fetch_text(src)
            for extinf, stream_url in parse_playlist(text):
                if stream_url in seen_urls:
                    continue
                if matches_hk(extinf, stream_url):
                    seen_urls.add(stream_url)
                    candidates.append((extinf, stream_url))
        except Exception as e:
            print(f"[WARN] Failed to fetch source {src}: {e}")

    print(f"Found {len(candidates)} unique HK candidate streams. Probing...")

    valid_entries = []
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = {pool.submit(check_stream, item): item for item in candidates}
        for fut in as_completed(futures):
            res = fut.result()
            if res:
                valid_entries.append(res)

    valid_entries.sort(key=lambda x: x[0])

    os.makedirs("dist", exist_ok=True)
    out_path = os.path.join("dist", "hk.m3u")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("#EXTM3U\n")
        for extinf, stream_url in valid_entries:
            f.write(f"{extinf}\n{stream_url}\n")

    print(f"Wrote {len(valid_entries)} playable channels to {out_path}")


if __name__ == "__main__":
    main()
