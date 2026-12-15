from __future__ import annotations

import io
import re
import shutil
from threading import Event
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urljoin

import httpx

from app.core.config import DEMO_BVID, redact_secrets
from app.core.parsers import InvalidBilibiliInputError, ParsedLink, _extract_page_from_url, parse_bilibili_input


CookieSource = str | io.StringIO


@dataclass
class EpisodeMeta:
    page: int
    title: str
    duration_sec: int


@dataclass
class CatalogResult:
    bvid: str
    title: str
    author: str
    source_url: str
    episodes: list[EpisodeMeta]
    preselected_p: int | None = None


@dataclass
class SubtitleFetchResult:
    status: str  # "available" | "anon_empty" | "login_required" | "rate_limited" | "captcha_blocked" | "access_restricted" | "network_error" | "invalid_url"
    source: str  # "bilibili_human" | "bilibili_ai" | "bilibili_unknown" | "none"
    lang: str = ""
    segments: list[dict[str, Any]] = field(default_factory=list)
    ignored_tracks: list[str] = field(default_factory=list)
    audio_available: bool = False
    error_code: str = ""
    error_message: str = ""
    video_title: str = ""
    duration_sec: int = 0


@dataclass
class AudioDownloadResult:
    success: bool
    audio_path: str = ""
    duration_sec: int = 0
    error_code: str = ""
    error_message: str = ""


class BilibiliAdapterProtocol(Protocol):
    def resolve_catalog(self, url_or_bvid: str, cookie_path: CookieSource | None = None) -> CatalogResult:
        ...

    def fetch_episode_subtitles(
        self, bvid: str, page: int, cookie_path: CookieSource | None = None
    ) -> SubtitleFetchResult:
        ...

    def download_episode_audio(
        self, bvid: str, page: int, output_dir: Path, cookie_path: CookieSource | None = None
    ) -> AudioDownloadResult:
        ...


class BilibiliAdapterError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def resolve_ffmpeg_executable() -> str | None:
    which = shutil.which("ffmpeg")
    if which:
        return which
    try:
        import imageio_ffmpeg  # type: ignore

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).exists():
            return exe
    except Exception:
        pass
    return None


def is_danmaku_track(lang_key: str, track_info: dict[str, Any] | None = None) -> bool:
    """yt-dlp 会把弹幕列入 subtitles，必须严格过滤 danmaku / xml 轨道。"""
    key = (lang_key or "").lower()
    if "danmaku" in key or "弹幕" in key:
        return True
    if track_info:
        ext = str(track_info.get("ext", "")).lower()
        name = str(track_info.get("name", "")).lower()
        url = str(track_info.get("url", "")).lower()
        if (
            ext == "xml" or "danmaku" in name or "弹幕" in name or "danmaku" in url
            or re.search(r"\.xml(?:[?#]|$)", url) or "//comment.bilibili.com/" in url
        ):
            return True
    return False


def classify_ytdlp_error(exc: Exception | str, secrets: list[str] | None = None) -> tuple[str, str]:
    # 签名 URL 不进入日志或数据库，也不能把 BV 号、时间戳中的数字误判为 HTTP 错误。
    raw = re.sub(r"(?i)https?://\S+", "[URL]", redact_secrets(str(exc), secrets))
    if isinstance(exc, BilibiliAdapterError):
        return exc.code, raw
    low = re.sub(r"BV[0-9A-Za-z]{10}", "", raw).lower()
    if isinstance(exc, httpx.HTTPStatusError):
        low = f"HTTP {exc.response.status_code}"
    if any(k in low for k in ("captcha", "geetest", "验证码", "human verification", "risk control", "-352")):
        return "captcha_blocked", raw
    if re.search(r"\b(?:429|412)\b", low) or any(k in low for k in ("too many requests", "rate limit", "风控", "频繁")):
        return "rate_limited", raw
    if re.search(r"\b401\b", low) or any(
        k in low for k in ("login", "logged in", "sign in", "cookies", "sessdata", "需要登录", "请先登录", "-101")
    ):
        return "login_required", raw
    if re.search(r"\b403\b", low) or any(
        k in low for k in ("forbidden", "geo-restricted", "copyright", "版权", "区域限制", "会员", "付费")
    ):
        return "access_restricted", raw
    if re.search(r"\b404\b", low) or any(
        k in low for k in ("not found", "video does not exist", "稿件不可见", "已失效", "不存在")
    ):
        return "invalid_url", raw
    return "network_error", raw


class _ExtractorLog:
    """只保留影响队列的信号，不将下载器原始输出（可能含登录信息）写入控制台。"""

    login_required = False
    risk_code = ""

    def debug(self, message: str) -> None:
        pass

    def error(self, message: str) -> None:
        pass

    def warning(self, message: str) -> None:
        code, _ = classify_ytdlp_error(message)
        if code in {"rate_limited", "captcha_blocked"}:
            self.risk_code = code
        elif code == "login_required" and "subtitle" in message.lower():
            self.login_required = True

    def check_risk(self) -> None:
        if self.risk_code:
            raise BilibiliAdapterError(self.risk_code, "B 站提示限流或人机验证，请稍后重试。")


def _cookie_stream(cookie_path: CookieSource) -> io.StringIO:
    """yt-dlp 退出时会回写 cookiefile。只传入内存副本，兼容网页粘贴的 Cookie 标头。"""
    try:
        if isinstance(cookie_path, io.StringIO):
            text = cookie_path.getvalue().lstrip("\ufeff").strip()
        else:
            text = Path(cookie_path).read_text(encoding="utf-8-sig").strip()
    except (ValueError, OSError):
        raise BilibiliAdapterError("login_required", "无法读取本机 B 站 Cookie 文件，请检查路径和编码。") from None

    rows = []
    if "\t" in text or text.startswith("#"):
        for line in text.splitlines():
            fields = line.removeprefix("#HttpOnly_").split("\t")
            if len(fields) != 7:
                continue
            domain, subdomains, _, secure, expires, key, _ = fields
            if not re.fullmatch(r"\.?(?:[a-z0-9-]+\.)*bilibili\.com", domain, re.I):
                continue
            # 只把合规的行传给 yt-dlp，防止它将无效的原始条目打印到 stderr。
            if (
                not re.fullmatch(r"[0-9]{0,12}", expires) or secure not in {"TRUE", "FALSE"}
                or not key or subdomains != ("TRUE" if domain.startswith(".") else "FALSE")
            ):
                continue
            rows.append("\t".join(fields))
    elif "\n" not in text:
        for pair in re.sub(r"(?i)^cookie\s*:\s*", "", text).split(";"):
            key, sep, value = pair.strip().partition("=")
            if sep and value and re.fullmatch(r"[\w.-]+", key):
                rows.append(f".bilibili.com\tTRUE\t/\tTRUE\t0\t{key}\t{value}")
    if not rows:
        raise BilibiliAdapterError("login_required", "未找到有效的 B 站 Cookie，请使用 Cookie 标头或 Netscape 格式。")
    return io.StringIO("# Netscape HTTP Cookie File\n" + "\n".join(rows) + "\n")


def _subtitle_candidates(
    info: dict[str, Any],
) -> tuple[list[tuple[str, dict[str, Any], str]], list[str]]:
    ignored: list[str] = []
    candidates = []
    ext_rank = {"json3": 0, "json": 1, "bcc": 1, "vtt": 2, "srt": 3}

    def _inspect_bucket(bucket: dict[str, Any] | None, is_auto_bucket: bool) -> None:
        if not isinstance(bucket, dict):
            return
        for lang_key, tracks in bucket.items():
            if not isinstance(lang_key, str) or not isinstance(tracks, list) or not tracks:
                continue
            if is_danmaku_track(lang_key):
                ignored.append(lang_key)
                continue
            lang = lang_key.lower()
            for t in tracks:
                if not isinstance(t, dict):
                    continue
                if is_danmaku_track(lang_key, t):
                    ignored.append(f"{lang_key}:danmaku")
                    continue
                if not t.get("url") and not str(t.get("data") or "").strip():
                    continue
                name = str(t.get("name", "")).lower()
                is_ai = is_auto_bucket or lang.startswith("ai-") or bool(re.search(r"(?<![a-z])ai(?![a-z])", name))
                source = "bilibili_ai" if is_ai else "bilibili_human"
                # 中文人工 > 其他人工 > 中文 AI > 其他 AI，优先尝试已有正文，避免额外请求。
                priority = (
                    is_ai, "zh" not in lang and "cn" not in lang, not t.get("data"),
                    ext_rank.get(str(t.get("ext", "")).lower(), 9),
                )
                candidates.append((priority, lang_key, t, source))

    _inspect_bucket(info.get("subtitles"), is_auto_bucket=False)
    _inspect_bucket(info.get("automatic_captions"), is_auto_bucket=True)

    candidates.sort(key=lambda item: item[0])
    return [(lang, track, source) for _, lang, track, source in candidates], sorted(set(ignored))


def filter_and_select_subtitle_track(
    info: dict[str, Any],
) -> tuple[str | None, dict[str, Any] | None, str, list[str]]:
    """按人工字幕优先于平台 AI 字幕的顺序选择一条非弹幕轨道。"""
    candidates, ignored = _subtitle_candidates(info)
    if not candidates:
        return None, None, "none", ignored
    lang, track, source = candidates[0]
    return lang, track, source, ignored


def _parse_subtitle_payload(payload: str, ext: str = "") -> list[dict[str, Any]]:
    from app.core.transcriber import parse_subtitle_text

    return parse_subtitle_text(payload, ext_hint=ext)


def _has_usable_audio_format(info: dict[str, Any]) -> bool:
    formats = info.get("formats")
    if isinstance(formats, list):
        for fmt in formats:
            if not isinstance(fmt, dict) or fmt.get("vcodec") not in (None, "none"):
                continue
            if fmt.get("acodec") not in (None, "none") or (fmt.get("url") and fmt.get("acodec") is None):
                return True
        if formats:
            return False
    return bool(info.get("url") and info.get("vcodec") in (None, "none") and info.get("acodec") != "none")


def _capture_catalog_metadata(ydl: Any, metadata: dict[str, Any]) -> None:
    """复用 yt-dlp 已解析的页面，避免为获取多 P 标题、时长和作者逐集请求。

    flat 模式通常只返回 ?p=N 链接。仅给本次提取器实例增加旁路读取，
    若上游更改页面结构，仍使用 flat 目录和 Pn 占位。
    """
    try:
        from yt_dlp.extractor.bilibili import BiliBiliIE
    except ImportError:
        return

    class CatalogIE(BiliBiliIE):
        @classmethod
        def ie_key(cls):
            return BiliBiliIE.ie_key()

        def _search_json(self, *args, **kwargs):
            result = super()._search_json(*args, **kwargs)
            if isinstance(result, dict) and isinstance(result.get("videoData"), dict):
                video = result["videoData"]
                owner = result.get("upData") or video.get("owner")
                if isinstance(owner, dict):
                    metadata["uploader"] = owner.get("name")
                pages = video.get("pages")
                if isinstance(pages, list):
                    metadata["pages"] = {
                        str(p.get("page")): p for p in pages if isinstance(p, dict)
                    }
            return result

    ydl.add_info_extractor(CatalogIE())


def _duration(value: Any) -> int:
    try:
        return max(0, int(float(value)))
    except (ValueError, TypeError, OverflowError):
        return 0


class YtDlpBilibiliAdapter:
    """基于 yt-dlp 的 B 站适配器。"""

    def __init__(self, timeout_sec: float = 15.0) -> None:
        self.timeout_sec = timeout_sec
        # 每个工作台独立持有，禁止把本次授权写入数据库或从 Cookie 推断。
        self._enabled = Event()

    @property
    def enabled(self) -> bool:
        return self._enabled.is_set()

    def set_access(self, *, platform_permission: bool, content_permission: bool) -> None:
        if platform_permission is True and content_permission is True:
            self._enabled.set()
        else:
            self._enabled.clear()

    def require_access(self) -> None:
        if not self.enabled:
            raise BilibiliAdapterError(
                "site_disabled",
                "站点采集已关闭。请导入本地文件，或取得平台书面许可和内容授权后在「会话与转写」启用。",
            )

    def _build_ydl_opts(
        self, cookie_path: CookieSource | None = None, extra: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        opts: dict[str, Any] = {
            "quiet": True,
            "logger": _ExtractorLog(),
            "skip_download": True,
            "socket_timeout": self.timeout_sec,
            "retries": 1,
        }
        ffmpeg_exe = resolve_ffmpeg_executable()
        if ffmpeg_exe:
            opts["ffmpeg_location"] = ffmpeg_exe
        if cookie_path:
            opts["cookiefile"] = _cookie_stream(cookie_path)
        if extra:
            opts.update(extra)
        return opts

    def _extract_info(
        self, target: str, cookie_path: CookieSource | None, extra: dict[str, Any],
        *, download: bool = False, catalog: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], _ExtractorLog]:
        self.require_access()
        if f"/video/{DEMO_BVID}" in target:
            raise BilibiliAdapterError("invalid_url", "示例仅供离线使用，没有对应原片。")
        import yt_dlp  # type: ignore

        opts = self._build_ydl_opts(cookie_path, extra)
        logger = opts["logger"]
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                if catalog is not None and hasattr(ydl, "add_info_extractor"):
                    _capture_catalog_metadata(ydl, catalog)
                info = ydl.extract_info(target, download=download)
        except Exception:
            logger.check_risk()
            raise
        logger.check_risk()
        if not isinstance(info, dict):
            raise BilibiliAdapterError("invalid_url", "未获取到有效的视频信息。")
        return info, logger

    def resolve_short_link(self, link: ParsedLink) -> ParsedLink:
        """只请求已解析的 b23.tv 短链，不发送 Cookie，不跟随任意重定向。"""
        if not link.short_url:
            return link
        try:
            self.require_access()
            resp = httpx.get(link.short_url, timeout=self.timeout_sec, follow_redirects=False)
            if not resp.is_redirect:
                resp.raise_for_status()
            target = parse_bilibili_input(urljoin(link.short_url, resp.headers.get("location", "")))
            if not target.bvid:
                raise BilibiliAdapterError("invalid_url", "短链未跳转到支持的 B 站视频。")
            page = link.preselected_p or target.preselected_p
            url = f"https://www.bilibili.com/video/{target.bvid}" + (f"?p={page}" if page else "")
            return replace(parse_bilibili_input(url), title_hint=link.title_hint)
        except InvalidBilibiliInputError as exc:
            raise BilibiliAdapterError("invalid_url", str(exc)) from None
        except Exception as exc:
            code, msg = classify_ytdlp_error(exc)
            raise BilibiliAdapterError(code, msg) from None

    def resolve_catalog(self, url_or_bvid: str, cookie_path: CookieSource | None = None) -> CatalogResult:
        try:
            link = self.resolve_short_link(parse_bilibili_input(url_or_bvid))
            selected = link.preselected_p
            # 带 ?p= 请求会触发 yt-dlp 单集模式，目录必须从不带分集参数的 BV 地址获取。
            bvid = link.bvid
            target = f"https://www.bilibili.com/video/{bvid}"
            metadata: dict[str, Any] = {}
            info, _ = self._extract_info(target, cookie_path, {"extract_flat": "in_playlist"}, catalog=metadata)
        except InvalidBilibiliInputError as exc:
            raise BilibiliAdapterError("invalid_url", str(exc)) from None
        except Exception as exc:
            code, msg = classify_ytdlp_error(exc)
            raise BilibiliAdapterError(code, msg) from None

        extracted = str(info.get("id") or "")
        if extracted.startswith("BV") and extracted.split("_")[0] != bvid:
            raise BilibiliAdapterError("invalid_url", "提取到的视频与输入的 BV 号不一致。")

        title = str(info.get("title") or info.get("fulltitle") or bvid)
        author = str(info.get("uploader") or info.get("channel") or metadata.get("uploader") or "")
        entries = info.get("entries")
        episodes: list[EpisodeMeta] = []
        if entries is not None and info.get("_type") != "multi_video":
            seen = set()
            for idx, entry in enumerate(entries, start=1):
                if not isinstance(entry, dict):
                    continue
                page = _extract_page_from_url(str(entry.get("url") or entry.get("webpage_url") or "")) or idx
                if page in seen:
                    continue
                seen.add(page)
                details = metadata.get("pages", {}).get(str(page), {})
                ep_title = str(entry.get("title") or entry.get("part") or details.get("part") or f"P{page}")
                ep_dur = _duration(entry.get("duration") or details.get("duration"))
                episodes.append(EpisodeMeta(page=page, title=ep_title, duration_sec=ep_dur))
            if not episodes:
                raise BilibiliAdapterError("invalid_url", "未获取到可用的分集目录。")
        else:
            episodes.append(
                EpisodeMeta(
                    page=1,
                    title=title,
                    duration_sec=_duration(info.get("duration")),
                )
            )

        return CatalogResult(
            bvid=bvid,
            title=title,
            author=author,
            source_url=target,
            episodes=episodes,
            preselected_p=selected,
        )

    def fetch_episode_subtitles(
        self, bvid: str, page: int, cookie_path: CookieSource | None = None
    ) -> SubtitleFetchResult:
        if not re.fullmatch(r"BV[0-9A-Za-z]{10}", bvid) or page < 1:
            return SubtitleFetchResult("invalid_url", "none", error_code="invalid_url", error_message="无效的 BV 号或分集。")

        ep_url = f"https://www.bilibili.com/video/{bvid}?p={page}"
        try:
            info, logger = self._extract_info(
                ep_url, cookie_path, {"writesubtitles": True, "writeautomaticsub": True, "noplaylist": True}
            )
        except Exception as exc:
            code, msg = classify_ytdlp_error(exc)
            return SubtitleFetchResult(code, "none", error_code=code, error_message=msg)

        candidates, ignored = _subtitle_candidates(info)
        audio_avail = _has_usable_audio_format(info)
        metadata = {"video_title": str(info.get("title") or "").strip(), "duration_sec": _duration(info.get("duration"))}
        for lang, track, source_label in candidates:
            payload = track.get("data")
            if not isinstance(payload, str) or not payload.strip():
                url = str(track.get("url") or "")
                if url.startswith("//"):
                    url = "https:" + url
                if not re.match(r"^https?://", url, re.I):
                    continue
                headers = {"User-Agent": "Mozilla/5.0", "Referer": ep_url}
                try:
                    self.require_access()
                    resp = httpx.get(url, headers=headers, timeout=self.timeout_sec, follow_redirects=False)
                    resp.raise_for_status()
                    payload = resp.text
                except Exception as exc:
                    code, msg = classify_ytdlp_error(exc)
                    return SubtitleFetchResult(
                        code, "none", ignored_tracks=ignored, audio_available=audio_avail,
                        error_code=code, error_message=msg,
                    )
            try:
                segments = _parse_subtitle_payload(payload, ext=str(track.get("ext") or ""))
            except (ValueError, TypeError, OverflowError):
                segments = []
            if segments:
                return SubtitleFetchResult(
                    status="available", source=source_label, lang=lang, segments=segments,
                    ignored_tracks=ignored, audio_available=audio_avail, **metadata,
                )
        if logger.login_required:
            return SubtitleFetchResult(
                "login_required", "none", ignored_tracks=ignored, audio_available=audio_avail, **metadata,
                error_code="login_required", error_message="B 站提示字幕需要登录，请补充或更新本机会话后重试。",
            )
        return SubtitleFetchResult(
            "anon_empty", "none", ignored_tracks=ignored, audio_available=audio_avail, **metadata,
            error_code="empty_subtitle_payload" if candidates else "no_subtitle",
            error_message="字幕轨道解析后为空。" if candidates else "未返回可用 CC/AI 字幕（已过滤弹幕轨道）。",
        )

    def download_episode_audio(
        self,
        bvid: str,
        page: int,
        output_dir: Path,
        cookie_path: CookieSource | None = None,
        cancel_check: Any = None,
    ) -> AudioDownloadResult:
        if not re.fullmatch(r"BV[0-9A-Za-z]{10}", bvid) or page < 1:
            return AudioDownloadResult(False, error_code="invalid_url", error_message="无效的 BV 号或分集。")

        output_dir.mkdir(parents=True, exist_ok=True)
        out_tmpl = str(output_dir / f"{bvid}_p{page}.%(ext)s")
        ep_url = f"https://www.bilibili.com/video/{bvid}?p={page}"

        def _hook(_d: dict[str, Any]) -> None:
            self.require_access()
            if cancel_check and cancel_check():
                raise RuntimeError("DOWNLOAD_CANCELLED")

        opts = {
            "skip_download": False,
            "format": "bestaudio",
            "outtmpl": out_tmpl,
            "noplaylist": True,
            "progress_hooks": [_hook],
            "postprocessors": [
                {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "128"}
            ],
        }
        try:
            _hook({})
            info, _ = self._extract_info(ep_url, cookie_path, opts, download=True)
        except Exception as exc:
            if "DOWNLOAD_CANCELLED" in str(exc):
                return AudioDownloadResult(success=False, error_code="cancelled", error_message="用户取消下载音频")
            code, msg = classify_ytdlp_error(exc)
            return AudioDownloadResult(success=False, error_code=code, error_message=msg)

        mp3_path = output_dir / f"{bvid}_p{page}.mp3"
        if not mp3_path.is_file() or not mp3_path.stat().st_size:
            return AudioDownloadResult(
                success=False,
                error_code="audio_missing",
                error_message="下载未生成有效的 MP3 音频文件，请检查 FFmpeg 设置后重试。",
            )

        dur = _duration(info.get("duration"))
        return AudioDownloadResult(
            success=True,
            audio_path=str(mp3_path),
            duration_sec=dur,
        )
