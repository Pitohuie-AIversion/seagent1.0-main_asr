"""Persist private feedback and normalized screenshots inside the trial directory."""

import hashlib
import hmac
import io
import json
import logging
from pathlib import Path
import re
import secrets
from tempfile import TemporaryDirectory
from threading import RLock

from src.trial_diagnostics import timestamp
from src.trial_followup import STAGES, advance, workflow
from src.trial_sessions import TrialError


NONCE = re.compile(r"[0-9a-f]{32}\Z")
TRIAL_ID = re.compile(r"[0-9a-f]{16}\Z")
FEEDBACK_ID = re.compile(r"FB-[A-F0-9]{16}\Z")
RECEIPT_SECRET = re.compile(r"[A-Za-z0-9_-]{43}\Z")
VIEWS = {"workspace", "monitor"}
STATUSES = {"open": "待处理", "investigating": "处理中", "resolved": "已处理"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGES = 3
MAX_DESCRIPTION = 4000
LOGGER = logging.getLogger(__name__)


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


class FeedbackChanged(TrialError):
    def __init__(self, feedback_id):
        super().__init__("原反馈已保存，新的内容尚未提交。", 409)
        self.feedback_id = feedback_id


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
            report = json.loads((directory / "feedback.json").read_text(encoding="utf-8"))
            if not isinstance(report, dict) or not all(isinstance(report.get(key), str)
                    for key in ("id", "trial_id", "status", "submitted_at")):
                raise ValueError("Invalid feedback record")
            return report
        except FileNotFoundError:
            raise TrialError("未找到该反馈。", 404) from None

    @staticmethod
    def _write(path, report):
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    @staticmethod
    def feedback_id(trial_id, nonce):
        return "FB-" + hashlib.sha256(f"{trial_id}:{nonce}".encode()).hexdigest()[:16].upper()

    def submit(self, trial_id, nonce, description, images, diagnostic):
        feedback_id = self.feedback_id(trial_id, nonce)
        destination = self._directory(trial_id, feedback_id)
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
                "receipt_secret": secrets.token_urlsafe(32),
                "workflow": {"stage": "open", "revision": 0, "events": []},
            }
            self._write(staging / "feedback.json", report)
            with self._lock:
                if destination.is_dir():
                    original = self._read(destination)
                    # Compare normalized images in display order, independent of upload names/metadata.
                    if (original.get("description") != text or original.get("attachments") != attachments
                            or any((destination / item["name"]).read_bytes() != (staging / item["name"]).read_bytes()
                                   for item in attachments)):
                        raise FeedbackChanged(feedback_id)
                    return original, False
                staging.rename(destination)
        return report, True

    def get(self, trial_id, feedback_id):
        return self._read(self._directory(trial_id, feedback_id))

    def list(self, search, stage=None):
        reports = []
        unavailable = 0
        for path in self.root.glob("*/feedback/FB-*/feedback.json"):
            if search and path.parent.name != search:
                continue
            try:
                report = self._read(path.parent)
                current = workflow(report)
                item = {key: report[key] for key in ("id", "trial_id", "status", "submitted_at")}
                item.update(stage=current["stage"], priority=current.get("triage", {}).get("priority"))
                reports.append(item)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                unavailable += 1
                LOGGER.warning("Unable to list feedback %s", path.parent.name)
        reports.sort(key=lambda item: (item["submitted_at"], item["id"], item["trial_id"]), reverse=True)
        if stage:
            reports = [item for item in reports if item["stage"] == stage]
        return reports, unavailable

    def set_status(self, trial_id, feedback_id, status):
        if not isinstance(status, str) or status not in STATUSES:
            raise TrialError("请选择有效的反馈状态。", 400)
        directory = self._directory(trial_id, feedback_id)
        with self._lock:
            report = self._read(directory)
            if report.get("workflow"):
                raise TrialError("该反馈已进入闭环流程，请记录当前处理步骤。", 409)
            report.update(status=status, updated_at=timestamp())
            self._replace(directory, report)
        return report

    def _replace(self, directory, report):
        temporary = directory / ".feedback.tmp"
        self._write(temporary, report)
        temporary.replace(directory / "feedback.json")

    def update_followup(self, trial_id, feedback_id, data):
        directory = self._directory(trial_id, feedback_id)
        with self._lock:
            report = advance(self._read(directory), data)
            if not report.get("receipt_secret"):
                report["receipt_secret"] = secrets.token_urlsafe(32)
            self._replace(directory, report)
            return report

    def public_status(self, receipt):
        message = "反馈回执无效，请使用提交反馈时提供的链接。"
        if not isinstance(receipt, str) or len(receipt) != 80 or receipt.count(".") != 2:
            raise TrialError(message, 404)
        trial_id, feedback_id, secret = receipt.split(".", 2)
        if not TRIAL_ID.fullmatch(trial_id) or not FEEDBACK_ID.fullmatch(feedback_id) or not RECEIPT_SECRET.fullmatch(secret):
            raise TrialError(message, 404)
        try:
            report = self.get(trial_id, feedback_id)
        except TrialError:
            raise TrialError(message, 404) from None
        if not hmac.compare_digest(report.get("receipt_secret", ""), secret):
            raise TrialError(message, 404)
        current = workflow(report)
        return {
            "id": feedback_id, "stage": STAGES[current["stage"]], "updated_at": report["updated_at"],
            "reply": current.get("public_reply"), "replied_at": current.get("replied_at"),
        }

    def attachment(self, trial_id, feedback_id, index):
        directory = self._directory(trial_id, feedback_id)
        attachments = self._read(directory)["attachments"]
        if not 1 <= index <= len(attachments):
            raise TrialError("未找到该截图。", 404)
        item = attachments[index - 1]
        return directory / item["name"]
