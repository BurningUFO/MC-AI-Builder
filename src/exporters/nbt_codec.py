"""Big-endian Java NBT with explicit, value-compatible Python tag types."""

import gzip
import io
from pathlib import Path
import struct
from typing import Iterable
import zlib


class NbtByte(int):
    pass


class NbtShort(int):
    pass


class NbtInt(int):
    pass


class NbtLong(int):
    pass


class NbtFloat(float):
    def __new__(cls, value: float = 0.0):
        return super().__new__(cls, struct.unpack(">f", struct.pack(">f", value))[0])


class NbtDouble(float):
    pass


class NbtByteArray(bytes):
    def __new__(cls, values: Iterable[int] = ()):
        if isinstance(values, (bytes, bytearray)):
            return super().__new__(cls, values)
        return super().__new__(cls, (value + 256 if -128 <= value < 0 else value for value in values))


class NbtString(str):
    pass


class NbtList(list):
    """A homogeneous list. Empty lists retain their element tag ID."""

    def __init__(self, values: Iterable = (), *, element_type: int | None = None):
        super().__init__(to_nbt(value) for value in values)
        self.element_type = element_type if element_type is not None else (_tag_id(self[0]) if self else 0)


class NbtCompound(dict):
    pass


class NbtIntArray(list):
    pass


class NbtLongArray(list):
    pass


_TAG_TYPES = (
    type(None), NbtByte, NbtShort, NbtInt, NbtLong, NbtFloat, NbtDouble,
    NbtByteArray, NbtString, NbtList, NbtCompound, NbtIntArray, NbtLongArray,
)
_TAG_IDS = {tag_type: tag_id for tag_id, tag_type in enumerate(_TAG_TYPES)}
_NUMBERS = tuple(struct.Struct(">" + code) for code in "bhiqfd")
_MIXED_LIST = "mcaibuilder:nbt_list"
_ESCAPED_COMPOUND = "mcaibuilder:nbt_compound"


def _tag_id(tag) -> int:
    return _TAG_IDS[type(tag)]


def to_nbt(obj):
    """Convert Python values to Java tags, with booleans represented as Byte 0/1.

    Explicit wrappers choose the wire type. Plain heterogeneous lists use a
    marked list of boxed entries because Java 1.20.1 lists have one element type.
    """
    if type(obj) in _TAG_IDS and obj is not None:
        return obj
    if isinstance(obj, bool):
        return NbtByte(obj)
    if isinstance(obj, int):
        return NbtInt(obj) if -(1 << 31) <= obj < (1 << 31) else NbtLong(obj)
    if isinstance(obj, float):
        return NbtDouble(obj)
    if isinstance(obj, str):
        return NbtString(obj)
    if isinstance(obj, (bytes, bytearray)):
        return NbtByteArray(obj)
    if isinstance(obj, dict):
        compound = NbtCompound({key: to_nbt(value) for key, value in obj.items()})
        if len(compound) == 1 and (_MIXED_LIST in compound or _ESCAPED_COMPOUND in compound):
            return NbtCompound({_ESCAPED_COMPOUND: compound})
        return compound
    if isinstance(obj, list):
        tags = [to_nbt(value) for value in obj]
        kinds = {_tag_id(tag) for tag in tags}
        if kinds == {3, 4} and all(type(value) is int for value in obj):
            return NbtList(NbtLong(value) for value in obj)
        if len(kinds) > 1:
            return NbtCompound({_MIXED_LIST: NbtList(NbtCompound({"": tag}) for tag in tags)})
        return NbtList(tags)
    raise TypeError(f"Cannot convert {type(obj).__name__} to NBT")


def from_nbt(tag, *, preserve_types: bool = False):
    """Convert a tag tree to Python values.

    With preserve_types, retain native wire types so imported block entity
    payloads can be written back with their original numeric widths and arrays.
    """
    if isinstance(tag, NbtCompound):
        if len(tag) == 1 and isinstance(tag.get(_MIXED_LIST), NbtList):
            entries = tag[_MIXED_LIST]
            if all(isinstance(entry, NbtCompound) and set(entry) == {""} for entry in entries):
                return [from_nbt(entry[""], preserve_types=preserve_types) for entry in entries]
        escaped = len(tag) == 1 and isinstance(tag.get(_ESCAPED_COMPOUND), NbtCompound)
        source = tag[_ESCAPED_COMPOUND] if escaped else tag
        values = {key: from_nbt(value, preserve_types=preserve_types) for key, value in source.items()}
        # Use a plain dict if an extension was decoded so to_nbt can rebuild it.
        if preserve_types and not escaped and all(type(value) in _TAG_IDS for value in values.values()):
            return NbtCompound(values)
        return values
    if isinstance(tag, NbtList):
        values = [from_nbt(value, preserve_types=preserve_types) for value in tag]
        if preserve_types and all(type(value) in _TAG_IDS for value in values):
            return NbtList(values, element_type=tag.element_type)
        return values
    if preserve_types:
        return tag
    if isinstance(tag, NbtByte) and tag in (0, 1):
        return bool(tag)
    if isinstance(tag, int):
        return int(tag)
    if isinstance(tag, float):
        return float(tag)
    if isinstance(tag, str):
        return str(tag)
    if isinstance(tag, NbtByteArray):
        return bytes(tag)
    if isinstance(tag, (NbtIntArray, NbtLongArray)):
        return list(tag)
    return tag


def _read_exact(stream: io.BytesIO, length: int) -> bytes:
    data = stream.read(length)
    if len(data) != length:
        raise ValueError("Truncated NBT payload")
    return data


def _write_number(stream: io.BytesIO, encoding: struct.Struct, value) -> None:
    try:
        stream.write(encoding.pack(value))
    except (struct.error, OverflowError) as error:
        raise ValueError(f"Value {value!r} is out of range for NBT {encoding.format}") from error


def _read_number(stream: io.BytesIO, encoding: struct.Struct):
    return encoding.unpack(_read_exact(stream, encoding.size))[0]


_UNSIGNED_SHORT = struct.Struct(">H")
_BYTE, _SHORT, _INT, _LONG, _FLOAT, _DOUBLE = _NUMBERS


def _modified_utf8(value: str) -> bytes:
    # Java DataOutput.writeUTF encodes UTF-16 code units, including surrogates.
    encoded = value.encode("utf-8", errors="surrogatepass")
    if not value.isascii() and any(ord(character) > 0xFFFF for character in value):
        units = value.encode("utf-16-be", errors="surrogatepass")
        value = "".join(chr(unit) for (unit,) in _UNSIGNED_SHORT.iter_unpack(units))
        encoded = value.encode("utf-8", errors="surrogatepass")
    return encoded.replace(b"\0", b"\xc0\x80")


def _write_string(stream: io.BytesIO, value: str) -> None:
    if not isinstance(value, str):
        raise TypeError(f"NBT names and strings must be str, got {type(value).__name__}")
    encoded = _modified_utf8(value)
    _write_number(stream, _UNSIGNED_SHORT, len(encoded))
    stream.write(encoded)


def _read_string(stream: io.BytesIO) -> str:
    encoded = _read_exact(stream, _read_number(stream, _UNSIGNED_SHORT))
    value = encoded.replace(b"\xc0\x80", b"\0").decode("utf-8", errors="surrogatepass")
    if b"\xed" in encoded:
        value = value.encode("utf-16-be", errors="surrogatepass").decode("utf-16-be", errors="surrogatepass")
    return value


def _write_payload(stream: io.BytesIO, tag_id: int, tag) -> None:
    if 1 <= tag_id <= 6:
        _write_number(stream, _NUMBERS[tag_id - 1], tag)
    elif tag_id == 7:
        _write_number(stream, _INT, len(tag))
        stream.write(tag)
    elif tag_id == 8:
        _write_string(stream, tag)
    elif tag_id == 9:
        element_type = tag.element_type
        if element_type not in range(len(_TAG_TYPES)) or (tag and element_type == 0):
            raise ValueError(f"Invalid NBT list element type {element_type!r}")
        _write_number(stream, _BYTE, element_type)
        _write_number(stream, _INT, len(tag))
        for value in tag:
            value = to_nbt(value)
            if _tag_id(value) != element_type:
                raise ValueError("NBT list elements must have the declared tag type")
            _write_payload(stream, element_type, value)
    elif tag_id == 10:
        for name, value in tag.items():
            value = to_nbt(value)
            value_id = _tag_id(value)
            _write_number(stream, _BYTE, value_id)
            _write_string(stream, name)
            _write_payload(stream, value_id, value)
        stream.write(b"\0")
    elif tag_id in (11, 12):
        _write_number(stream, _INT, len(tag))
        encoding = _INT if tag_id == 11 else _LONG
        for value in tag:
            _write_number(stream, encoding, value)


def _read_payload(stream: io.BytesIO, tag_id: int):
    if 1 <= tag_id <= 6:
        return _TAG_TYPES[tag_id](_read_number(stream, _NUMBERS[tag_id - 1]))
    if tag_id == 7:
        length = _read_number(stream, _INT)
        if length < 0:
            raise ValueError("Negative NBT byte array length")
        return NbtByteArray(_read_exact(stream, length))
    if tag_id == 8:
        return NbtString(_read_string(stream))
    if tag_id == 9:
        element_type = _read_number(stream, _BYTE)
        length = _read_number(stream, _INT)
        if element_type not in range(len(_TAG_TYPES)) or (length > 0 and element_type == 0):
            raise ValueError(f"Invalid NBT list element type {element_type}")
        return NbtList(
            (_read_payload(stream, element_type) for _ in range(length)),
            element_type=element_type,
        )
    if tag_id == 10:
        compound = NbtCompound()
        while value_id := _read_number(stream, _BYTE):
            name = _read_string(stream)
            compound[name] = _read_payload(stream, value_id)
        return compound
    if tag_id in (11, 12):
        length = _read_number(stream, _INT)
        if length < 0:
            raise ValueError("Negative NBT array length")
        encoding = _INT if tag_id == 11 else _LONG
        data = _read_exact(stream, length * encoding.size)
        return _TAG_TYPES[tag_id](value for (value,) in encoding.iter_unpack(data))
    raise ValueError(f"Unknown NBT tag ID {tag_id}")


def encode_nbt(root: NbtCompound | dict, *, name: str = "", compression: str = "gzip") -> bytes:
    """Encode a named root TAG_Compound."""
    root = to_nbt(root)
    if not isinstance(root, NbtCompound):
        raise TypeError("Java NBT requires a root TAG_Compound")
    stream = io.BytesIO()
    stream.write(b"\x0a")
    _write_string(stream, name)
    _write_payload(stream, 10, root)
    data = stream.getvalue()
    if compression == "gzip":
        return gzip.compress(data, mtime=0)
    if compression == "zlib":
        return zlib.compress(data)
    if compression == "none":
        return data
    raise ValueError(f"Unsupported NBT compression {compression!r}")


def decode_nbt(data: bytes) -> tuple[str, NbtCompound]:
    """Read gzip, zlib or raw Java NBT, returning the root name and tags."""
    if data.startswith(b"\x1f\x8b"):
        data = gzip.decompress(data)
    elif data.startswith(b"\x78"):
        data = zlib.decompress(data)
    if not data.startswith(b"\x0a"):
        raise ValueError("Expected a root NBT TAG_Compound")
    stream = io.BytesIO(data)
    stream.read(1)
    name = _read_string(stream)
    root = _read_payload(stream, 10)
    if stream.read(1):
        raise ValueError("Unexpected data after the root NBT compound")
    return name, root


def write_nbt(root: NbtCompound | dict, destination: Path, *, name: str = "", compression: str = "gzip") -> Path:
    data = encode_nbt(root, name=name, compression=compression)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(data)
    return destination


def read_nbt(source: Path) -> tuple[str, NbtCompound]:
    return decode_nbt(source.read_bytes())
