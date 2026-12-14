"""Persist private feedback and normalized screenshots inside the trial directory."""

import hashlib
import io
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import RLock

from src.trial_diagnostics import timestamp
from src.trial_sessions import TrialError


NONCE = re.compile(r"[0-9a-f]{32}\Z")
TRIAL_ID = re.compile(r"[0-9a-f]{16}\Z")
FEEDBACK_ID = re.compile(r"FB-[A-F0-9]{16}\Z")
VIEWS = {"workspace", "monitor"}
STATUSES = {"open": "待处理", "investigating": "处理中", "resolved": "已处理"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGES = 3
MAX_DESCRIPTION = 4000


def feedback_context(data):
    nonce, view = data.get("nonce"), data.get("view")
    if not isinstance(nonce, str) or not NONCE.fullmatch(nonce) or not isinstance(view, str) or view not in VIEWS:
        raise TrialError("反馈上下文无效，请重新打开反馈表单。", 400)
    return nonce, view


def normalize_image(upload):
    try:
        from PIL import Image, ImageOps, UnidentifiedImageError
    except ImportError as exc:
        raise TrialError("截图处理组件暂不可用，可先提交文字反馈。", 503) from exc

    source = upload.stream.read(MAX_IMAGE_BYTES + 1)
    if len(source) > MAX_IMAGE_BYTES:
        raise TrialError("单张截图须小于或等于 5 MB。", 413)
    try:
        with Image.open(io.BytesIO(source), formats=("PNG", "JPEG", "WEBP")) as image:
            if image.width * image.height > 12_000_000 or getattr(image, "is_animated", False):
                raise TrialError("请使用静态截图，像素总数须不超过 1200 万。", 400)
            oriented = ImageOps.exif_transpose(image)
            mode = "RGBA" if image.format != "JPEG" else "RGB"
            clean = Image.new(mode, oriented.size)
            clean.paste(oriented.convert(mode))
            output = io.BytesIO()
            if mode == "RGB":
                clean.save(output, format="JPEG", quality=92, subsampling=0)
                ext = "jpg"
            else:
                clean.save(output, format="PNG")
                ext = "png"
    except TrialError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        raise TrialError("无法读取截图，请上传有效的 PNG、JPEG 或 WebP 图片。", 400) from exc
    if output.tell() > MAX_IMAGE_BYTES:
        raise TrialError("截图处理后超过 5 MB，请裁剪后重试。", 413)
    return ext, output.getvalue()


class TrialFeedback:
    def __init__(self, root: Path):
        self.root = root
        self._lock = RLock()

    def _directory(self, trial_id, feedback_id):
        if not TRIAL_ID.fullmatch(trial_id) or not FEEDBACK_ID.fullmatch(feedback_id):
            raise TrialError("未找到该反馈。", 404)
        return self.root / trial_id / "feedback" / feedback_id

    @staticmethod
    def _read(directory):
        try:
            return json.loads((directory / "feedback.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise TrialError("未找到该反馈。", 404) from None

    @staticmethod
    def _write(path, report):
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def submit(self, trial_id, nonce, description, images, diagnostic):
        feedback_id = "FB-" + hashlib.sha256(f"{trial_id}:{nonce}".encode()).hexdigest()[:16].upper()
        destination = self._directory(trial_id, feedback_id)
        with self._lock:
            if destination.is_dir():
                return self._read(destination), False
        text = description.strip()
        if not text or len(text) > MAX_DESCRIPTION:
            raise TrialError("请填写问题描述，最多 4000 字。", 400)
        if len(images) > MAX_IMAGES:
            raise TrialError("每条反馈最多可附 3 张截图。", 400)
        destination.parent.mkdir(mode=0o700, exist_ok=True)
        with TemporaryDirectory(prefix=".feedback-", dir=destination.parent) as scratch:
            staging = Path(scratch)
            attachments = []
            for index, upload in enumerate(images, 1):
                ext, content = normalize_image(upload)
                name = f"screenshot-{index}.{ext}"
                (staging / name).write_bytes(content)
                attachments.append({"index": index, "name": name, "bytes": len(content)})
            now = timestamp()
            report = {
                "id": feedback_id, "trial_id": trial_id, "description": text, "attachments": attachments,
                "status": "open", "submitted_at": now, "updated_at": now, "diagnostic": diagnostic,
            }
            self._write(staging / "feedback.json", report)
            with self._lock:
                if destination.is_dir():
                    return self._read(destination), False
                staging.rename(destination)
        return report, True

    def get(self, trial_id, feedback_id):
        return self._read(self._directory(trial_id, feedback_id))

    def list(self, search):
        reports = []
        for path in self.root.glob("*/feedback/FB-*/feedback.json"):
            if search and path.parent.name != search:
                continue
            report = self._read(path.parent)
            reports.append({key: report[key] for key in
                            ("id", "trial_id", "status", "submitted_at")})
        return sorted(reports, key=lambda item: item["submitted_at"], reverse=True)[:50]

    def set_status(self, trial_id, feedback_id, status):
        if not isinstance(status, str) or status not in STATUSES:
            raise TrialError("请选择有效的反馈状态。", 400)
        directory = self._directory(trial_id, feedback_id)
        with self._lock:
            report = self._read(directory)
            report.update(status=status, updated_at=timestamp())
            temporary = directory / ".feedback.tmp"
            self._write(temporary, report)
            temporary.replace(directory / "feedback.json")
        return report

    def attachment(self, trial_id, feedback_id, index):
        directory = self._directory(trial_id, feedback_id)
        attachments = self._read(directory)["attachments"]
        if not 1 <= index <= len(attachments):
            raise TrialError("未找到该截图。", 404)
        item = attachments[index - 1]
        return directory / item["name"]
