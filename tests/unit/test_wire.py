import json
import unittest
from pathlib import Path

from jarvis import schema, wire
from jarvis.wire import (
    FLAG_FIRST,
    FLAG_LAST,
    HEADER_SIZE,
    CloseCode,
    Frame,
    Kind,
    PieceAssembler,
    SeqCounter,
    WireError,
    decode_frame,
    encode_frame,
    response_newer,
    response_stream,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "wire_frames.json"


class HeaderTest(unittest.TestCase):
    def test_layout_is_16_bytes_big_endian(self) -> None:
        self.assertEqual(HEADER_SIZE, 16)
        frame = encode_frame(Kind.VOICE, b"\xaa", stream=0x0102, seq=0x03040506, t_us=0x0708090A0B0C0D0E, flags=0)
        self.assertEqual(frame.hex(), "04000102030405060708090a0b0c0d0eaa")

    def test_round_trip_every_kind(self) -> None:
        for kind in Kind:
            with self.subTest(kind=kind):
                data = encode_frame(kind, b"payload", stream=5, seq=6, t_us=7, flags=FLAG_FIRST | FLAG_LAST)
                self.assertEqual(
                    decode_frame(data),
                    Frame(kind=kind, flags=FLAG_FIRST | FLAG_LAST, stream=5, seq=6, t_us=7, payload=b"payload"),
                )

    def test_decoded_kind_is_enum(self) -> None:
        self.assertIs(decode_frame(encode_frame(1, b"", seq=0, t_us=0)).kind, Kind.MIC)

    def test_max_field_values(self) -> None:
        data = encode_frame(Kind.VOICE, b"", stream=2**16 - 1, seq=2**32 - 1, t_us=2**64 - 1, flags=FLAG_FIRST | FLAG_LAST)
        frame = decode_frame(data)
        self.assertEqual((frame.stream, frame.seq, frame.t_us), (2**16 - 1, 2**32 - 1, 2**64 - 1))

    def test_accepts_bytearray_and_memoryview(self) -> None:
        data = encode_frame(Kind.MIC, bytearray(b"\x01\x02"), seq=1, t_us=2)
        self.assertEqual(decode_frame(memoryview(data)).payload, b"\x01\x02")
        self.assertEqual(decode_frame(bytearray(data)).payload, b"\x01\x02")


class EncodeErrorsTest(unittest.TestCase):
    def test_unknown_kind(self) -> None:
        for kind in (0, 7, 255):
            with self.subTest(kind=kind), self.assertRaises(WireError):
                encode_frame(kind, b"", seq=0, t_us=0)

    def test_out_of_range_fields(self) -> None:
        cases = {
            "stream": dict(stream=2**16, seq=0, t_us=0),
            "seq": dict(seq=2**32, t_us=0),
            "t_us": dict(seq=0, t_us=2**64),
            "negative seq": dict(seq=-1, t_us=0),
            "flags": dict(seq=0, t_us=0, flags=256),
        }
        for name, kwargs in cases.items():
            with self.subTest(name), self.assertRaises(WireError):
                encode_frame(Kind.MIC, b"", **kwargs)

    def test_undefined_flag_bits(self) -> None:
        with self.assertRaises(WireError):
            encode_frame(Kind.SCREEN, b"", seq=0, t_us=0, flags=4)

    def test_non_int_fields(self) -> None:
        for kwargs in (dict(seq=1.0, t_us=0), dict(seq=0, t_us=True), dict(seq=0, t_us=0, stream="1")):
            with self.subTest(kwargs=kwargs), self.assertRaises(WireError):
                encode_frame(Kind.MIC, b"", **kwargs)


class DecodeErrorsTest(unittest.TestCase):
    def test_short_data(self) -> None:
        for length in (0, 1, 15):
            with self.subTest(length=length), self.assertRaises(WireError):
                decode_frame(b"\x01" * length)

    def test_header_only_is_valid(self) -> None:
        self.assertEqual(decode_frame(encode_frame(Kind.MIC, b"", seq=0, t_us=0)).payload, b"")

    def test_unknown_kind(self) -> None:
        for kind in (0, 7, 255):
            with self.subTest(kind=kind), self.assertRaises(WireError):
                decode_frame(bytes([kind]) + bytes(15))

    def test_reserved_flag_bits_are_kept(self) -> None:
        frame = decode_frame(bytes([2, 0x81]) + bytes(14))
        self.assertEqual(frame.flags, 0x81)
        self.assertTrue(frame.flags & FLAG_FIRST)


class FixturesTest(unittest.TestCase):
    def test_fixtures_match_encoder_and_decoder(self) -> None:
        document = json.loads(FIXTURES.read_text())
        frames = document["frames"]
        self.assertGreaterEqual(len(frames), 6)
        self.assertTrue(any(int(f["t_us"]) > 2**53 for f in frames))
        self.assertTrue(any(f["seq"] == 2**32 - 1 for f in frames))
        self.assertTrue(any(f["stream"] == 2**16 - 1 for f in frames))
        self.assertEqual({f["kind"] for f in frames}, {int(k) for k in Kind})
        for fixture in frames:
            with self.subTest(fixture["name"]):
                payload = bytes.fromhex(fixture["payload_hex"])
                t_us = int(fixture["t_us"])
                encoded = encode_frame(
                    fixture["kind"], payload, stream=fixture["stream"], seq=fixture["seq"], t_us=t_us, flags=fixture["flags"]
                )
                self.assertEqual(encoded.hex(), fixture["frame_hex"])
                self.assertEqual(
                    decode_frame(bytes.fromhex(fixture["frame_hex"])),
                    Frame(Kind(fixture["kind"]), fixture["flags"], fixture["stream"], fixture["seq"], t_us, payload),
                )

    def test_schema_binary_examples_decode(self) -> None:
        document = json.loads(schema.SCHEMA_PATH.read_text())
        binary = document["x-binary"]
        self.assertEqual(binary["header"]["struct"], wire.HEADER.format)
        self.assertEqual(binary["header"]["size"], HEADER_SIZE)
        self.assertEqual(binary["flags"], {"FIRST": FLAG_FIRST, "LAST": FLAG_LAST})
        self.assertEqual({int(k) for k in binary["kinds"]}, {int(k) for k in Kind})
        self.assertIn(5, {example["kind"] for example in binary["examples"]})
        for example in binary["examples"]:
            with self.subTest(example["name"]):
                frame = decode_frame(bytes.fromhex(example["frame_hex"]))
                self.assertEqual(
                    (frame.kind, frame.flags, frame.stream, frame.seq, frame.t_us, frame.payload.hex()),
                    (example["kind"], example["flags"], example["stream"], example["seq"], int(example["t_us"]), example["payload_hex"]),
                )


class SeqCounterTest(unittest.TestCase):
    def test_counts_per_kind_from_zero(self) -> None:
        counter = SeqCounter()
        self.assertEqual([counter.next(Kind.MIC) for _ in range(3)], [0, 1, 2])
        self.assertEqual(counter.next(Kind.VOICE), 0)
        self.assertEqual(counter.next(Kind.MIC), 3)

    def test_wraps_at_2_32(self) -> None:
        counter = SeqCounter()
        counter._next[Kind.MIC] = 2**32 - 1
        self.assertEqual(counter.next(Kind.MIC), 2**32 - 1)
        self.assertEqual(counter.next(Kind.MIC), 0)


class ResponseNumberTest(unittest.TestCase):
    def test_response_stream_masks_to_u16(self) -> None:
        self.assertEqual(response_stream(1), 1)
        self.assertEqual(response_stream(65536), 0)
        self.assertEqual(response_stream(70000), 70000 - 65536)

    def test_newer_plain(self) -> None:
        self.assertTrue(response_newer(2, 1))
        self.assertFalse(response_newer(1, 2))
        self.assertFalse(response_newer(5, 5))

    def test_newer_across_wrap(self) -> None:
        self.assertTrue(response_newer(0, 65535))
        self.assertTrue(response_newer(3, 65530))
        self.assertFalse(response_newer(65535, 0))

    def test_half_range_boundary(self) -> None:
        self.assertTrue(response_newer(32767, 0))
        self.assertFalse(response_newer(32768, 0))


def piece(stream: int, seq: int, payload: bytes, *, first: bool = False, last: bool = False) -> Frame:
    flags = (FLAG_FIRST if first else 0) | (FLAG_LAST if last else 0)
    return Frame(kind=Kind.SCREEN, flags=flags, stream=stream, seq=seq, t_us=0, payload=payload)


class PieceAssemblerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.drops: list[str] = []
        self.assembler = PieceAssembler(100, self.drops.append)

    def feed(self, *pieces: Frame) -> list[bytes]:
        return [p for p in (self.assembler.add(piece) for piece in pieces) if p is not None]

    def test_single_piece_frame_has_both_flags(self) -> None:
        self.assertEqual(self.feed(piece(7, 0, b"abc", first=True, last=True)), [b"abc"])
        self.assertEqual(self.drops, [])

    def test_pieces_join_in_order(self) -> None:
        out = self.feed(piece(1, 10, b"ab", first=True), piece(1, 11, b"cd"), piece(1, 12, b"ef", last=True))
        self.assertEqual(out, [b"abcdef"])
        self.assertEqual(self.drops, [])

    def test_frame_id_wraps_from_65535_to_0(self) -> None:
        out = self.feed(
            piece(65535, 0, b"a", first=True), piece(65535, 1, b"b", last=True),
            piece(0, 2, b"c", first=True), piece(0, 3, b"d", last=True),
        )
        self.assertEqual(out, [b"ab", b"cd"])
        self.assertEqual(self.drops, [])

    def test_seq_wraps_inside_a_frame(self) -> None:
        out = self.feed(piece(3, 2**32 - 1, b"a", first=True), piece(3, 0, b"b", last=True))
        self.assertEqual(out, [b"ab"])

    def test_new_first_drops_the_unfinished_frame(self) -> None:
        out = self.feed(piece(1, 0, b"a", first=True), piece(2, 1, b"b", first=True), piece(2, 2, b"c", last=True))
        self.assertEqual(out, [b"bc"])
        self.assertEqual(self.drops, ["unfinished"])

    def test_piece_of_another_frame_drops_the_frame_and_the_rest_of_both(self) -> None:
        out = self.feed(
            piece(1, 0, b"a", first=True),
            piece(2, 1, b"x"),  # interleaved: frame 1 is dropped, frame 2 has no start
            piece(2, 2, b"y", last=True),  # rest of frame 2: discarded without another report
            piece(1, 3, b"b", last=True),  # rest of frame 1: nothing in assembly
            piece(3, 4, b"ok", first=True, last=True),
        )
        self.assertEqual(out, [b"ok"])
        self.assertEqual(self.drops, ["interleaved", "orphan_piece"])

    def test_missing_piece_drops_the_frame_and_skips_its_rest(self) -> None:
        out = self.feed(
            piece(1, 0, b"a", first=True), piece(1, 2, b"c"), piece(1, 3, b"d", last=True),
            piece(2, 4, b"e", first=True, last=True),
        )
        self.assertEqual(out, [b"e"])
        self.assertEqual(self.drops, ["missing_piece"])

    def test_missing_last_piece_is_found_at_the_next_first(self) -> None:
        out = self.feed(piece(1, 0, b"a", first=True), piece(1, 1, b"b"), piece(2, 3, b"z", first=True, last=True))
        self.assertEqual(out, [b"z"])
        self.assertEqual(self.drops, ["unfinished"])

    def test_orphan_pieces_are_counted(self) -> None:
        self.assertEqual(self.feed(piece(1, 0, b"a"), piece(1, 1, b"b", last=True)), [])
        self.assertEqual(self.drops, ["orphan_piece", "orphan_piece"])

    def test_oversize_frame_is_dropped_and_its_rest_skipped(self) -> None:
        out = self.feed(
            piece(1, 0, bytes(60), first=True), piece(1, 1, bytes(41)), piece(1, 2, bytes(10), last=True),
            piece(2, 3, bytes(100), first=True, last=True),
        )
        self.assertEqual(out, [bytes(100)])  # exactly max_bytes is allowed
        self.assertEqual(self.drops, ["oversize"])

    def test_oversize_single_piece(self) -> None:
        self.assertEqual(self.feed(piece(1, 0, bytes(101), first=True, last=True)), [])
        self.assertEqual(self.drops, ["oversize"])
        self.assertEqual(self.feed(piece(1, 1, b"x", first=True, last=True)), [b"x"])

    def test_bad_limit(self) -> None:
        with self.assertRaises(ValueError):
            PieceAssembler(0, self.drops.append)

    def test_kind_5_snapshot_pieces_join_up_to_the_12_mb_limit(self) -> None:
        # The snapshot sender cuts the image into pieces of at most 8 KB including the 16-byte header.
        limit = 12 * 1024 * 1024
        assembler = PieceAssembler(limit, self.drops.append)
        size = 8192 - HEADER_SIZE
        image = b"\x89PNG\r\n\x1a\n" + bytes(limit - 8)
        frames = []
        for index, offset in enumerate(range(0, len(image), size)):
            flags = (FLAG_FIRST if offset == 0 else 0) | (FLAG_LAST if offset + size >= len(image) else 0)
            wire_frame = encode_frame(Kind.SNAPSHOT, image[offset : offset + size], stream=9, seq=index, t_us=0, flags=flags)
            self.assertLessEqual(len(wire_frame), 8192)
            frames.append(decode_frame(wire_frame))
        out = [p for p in (assembler.add(f) for f in frames) if p is not None]
        self.assertEqual(out, [image])  # exactly 12 MB is accepted
        one_more = Frame(Kind.SNAPSHOT, FLAG_FIRST | FLAG_LAST, 10, 0, 0, image + b"x")
        self.assertIsNone(assembler.add(one_more))
        self.assertEqual(self.drops, ["oversize"])


class ConstantsTest(unittest.TestCase):
    def test_protocol_constants(self) -> None:
        self.assertEqual(wire.PROTOCOL_VERSION, 1)
        self.assertEqual((FLAG_FIRST, FLAG_LAST), (1, 2))
        self.assertEqual(
            [(k.name, int(k)) for k in Kind],
            [("MIC", 1), ("SCREEN", 2), ("CAMERA", 3), ("VOICE", 4), ("SNAPSHOT", 5), ("PLAYED", 6)],
        )
        self.assertEqual(
            {c.name: int(c) for c in CloseCode},
            {
                "PROTOCOL_VERSION": 4400,
                "BAD_TOKEN": 4401,
                "BAD_ORIGIN": 4403,
                "TAKEN_OVER": 4409,
                "SERVICE_RESTART": 1012,
            },
        )


if __name__ == "__main__":
    unittest.main()
