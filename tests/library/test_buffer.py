import unittest
from airtouch2.common.Buffer import Buffer

# AC1 "zero-byte read from a fully read buffer returns b'' without raising" -> unit (pure logic)
# AC2 "reading 1+ bytes past the end still raises BufferError" -> unit (pure logic)
# Guard boundary: negative size on a fully read buffer still raises -> unit (pure logic)
# Zero-byte read on a partly read buffer keeps the position -> unit (pure logic)


class TestBufferReadBytes(unittest.TestCase):
    def test_zero_byte_read_after_fully_read_returns_empty(self):
        buffer = Buffer.from_bytes(b"\x01\x02\x03")
        self.assertEqual(bytes(buffer.read_bytes(3)), b"\x01\x02\x03")
        self.assertEqual(bytes(buffer.read_bytes(0)), b"")

    def test_zero_byte_read_does_not_move_read_position(self):
        buffer = Buffer.from_bytes(b"\x01\x02\x03")
        buffer.read_bytes(3)
        buffer.read_bytes(0)
        with self.assertRaises(BufferError):
            buffer.read_bytes(1)

    def test_zero_byte_read_on_partly_read_buffer_keeps_position(self):
        buffer = Buffer.from_bytes(b"\x01\x02\x03")
        buffer.read_bytes(1)
        self.assertEqual(bytes(buffer.read_bytes(0)), b"")
        self.assertEqual(bytes(buffer.read_bytes(2)), b"\x02\x03")

    def test_negative_read_on_fully_read_buffer_still_raises(self):
        buffer = Buffer.from_bytes(b"\x01\x02\x03")
        buffer.read_bytes(3)
        with self.assertRaises(BufferError):
            buffer.read_bytes(-1)

    def test_read_past_end_still_raises(self):
        buffer = Buffer.from_bytes(b"\x01\x02\x03")
        buffer.read_bytes(3)
        with self.assertRaises(BufferError):
            buffer.read_bytes(1)
        with self.assertRaises(BufferError):
            buffer.read_bytes(5)
