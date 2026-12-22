"""Strict decoding and functional verification of one fully specified digest vector."""

import base64
import binascii
import hashlib
import hmac
import json
import re
from pathlib import Path


MAX_BYTES = 256 * 1024
DIGESTS = {
    "sha224": hashlib.sha224, "sha256": hashlib.sha256,
    "sha384": hashlib.sha384, "sha512": hashlib.sha512,
    "sha3224": hashlib.sha3_224, "sha3256": hashlib.sha3_256,
    "sha3384": hashlib.sha3_384, "sha3512": hashlib.sha3_512,
}


class InvalidVector(ValueError):
    """Only fixed, non-sensitive messages are shown in reports."""


def receive(description, files, root=None):
    if any(str(f).startswith("[下载失败]") for f in files):
        raise InvalidVector("附件下载失败，未使用不完整的输入。")
    if len(files) > 1:
        raise InvalidVector("一次只能验证一份 JSON 测试向量。")
    if files:
        if description.lstrip().lower().startswith(("{", "```json")):
            raise InvalidVector("题面和附件同时提供了向量，请只保留一份。")
        path = Path(files[0]).expanduser()
        try:
            if (path.suffix.lower() not in (".json", ".txt") or path.is_symlink()
                    or not path.is_file() or (root and path.resolve().parent != Path(root).resolve())):
                raise InvalidVector("只接受任务内的普通 JSON 或 TXT 文件。")
            with path.open("rb") as stream:
                data = stream.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise InvalidVector("输入超过 256 KiB。")
            description = data.decode("utf-8-sig")
        except (OSError, UnicodeError, RuntimeError) as exc:
            raise InvalidVector("附件不可读或不是 UTF-8 文本。") from exc
    if not description.strip():
        raise InvalidVector("缺少 JSON 测试向量。")
    if len(description.encode("utf-8", "replace")) > MAX_BYTES:
        raise InvalidVector("输入超过 256 KiB。")
    fenced = re.fullmatch(r"```json\s*([\s\S]*?)\s*```", description.strip(), re.I)
    return fenced.group(1) if fenced else description


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InvalidVector("JSON 含重复字段。")
        result[key] = value
    return result


def parse(text):
    try:
        doc = json.loads(text, object_pairs_hook=_unique)
    except InvalidVector:
        raise
    except (ValueError, RecursionError) as exc:
        raise InvalidVector("仅支持完整的 JSON 摘要测试向量。") from exc
    if not isinstance(doc, dict):
        raise InvalidVector("输入必须是单个 JSON 对象。")
    missing = [k for k in ("algorithm", "message", "expected_hex") if k not in doc]
    if missing:
        raise InvalidVector("缺少字段 " + "、".join(missing))
    if doc.keys() - {"algorithm", "message", "encoding", "expected_hex"}:
        raise InvalidVector("存在不支持的字段。")
    if not all(isinstance(v, str) for v in doc.values()):
        raise InvalidVector("向量中的字段值必须是字符串。")
    return doc


def parameters(doc):
    algorithm = doc["algorithm"].lower()
    if not re.fullmatch(r"sha(?:3)?[-_]?(?:224|256|384|512)", algorithm):
        raise InvalidVector("仅支持 SHA-2 和 SHA-3 的 224、256、384、512 位摘要。")
    constructor = DIGESTS[algorithm.replace("-", "").replace("_", "")]
    size = constructor().digest_size * 2
    if len(doc["expected_hex"]) != size or not re.fullmatch("[0-9a-fA-F]+", doc["expected_hex"]):
        raise InvalidVector(f"expected_hex 必须是 {size} 位十六进制字符串。")
    return constructor, bytes.fromhex(doc["expected_hex"])


def decode(doc):
    message = doc["message"]
    encoding = doc.get("encoding", "utf-8").lower()
    try:
        if encoding == "utf-8":
            return message.encode()
        if encoding == "hex" and re.fullmatch(r"(?:[a-fA-F0-9]{2})*", message):
            return bytes.fromhex(message)
        if encoding == "base64":
            data = base64.b64decode(message, validate=True)
            if base64.b64encode(data).decode() == message:
                return data
    except (binascii.Error, ValueError):
        pass
    raise InvalidVector("消息编码无效。请使用 UTF-8、完整字节的 hex 或标准 Base64。")


def verify(constructor, message, expected):
    return hmac.compare_digest(constructor(message).digest(), expected)
