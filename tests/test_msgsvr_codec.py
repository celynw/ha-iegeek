"""Wire compatibility of the embedded signaling codec with synthetic IDs."""
import unittest

try:
    from custom_components.iegeek.runtime import msgsvr_codec as codec
except ModuleNotFoundError as error:
    if error.name != "Crypto":
        raise
    codec = None


@unittest.skipIf(codec is None, "Run with project virtualenv for PyCryptodome")
class CodecTest(unittest.TestCase):
    def test_standby_ack(self):
        self.assertEqual(codec.build_frame(0xA5, 0xB2, 0xD0, "", encrypt=False),
                         bytes.fromhex("e6a5b2d0d3e60000009d"))

    def test_registration_vector_and_invalid_frames(self):
        frame = bytes.fromhex("e6a5b2c1d3e61880ce574bfa9139a4d1d920d225293eb198b4aa7cb7ba5b0151419d")
        self.assertEqual(codec.build_frame(0xA5, 0xB2, 0xC1, '{"uuid":"fixture"}'), frame)
        self.assertEqual(codec.parse_frame(frame)["json"], {"uuid": "fixture"})
        for invalid in (frame[:7], frame[:-1], frame[:-2] + b"\x00\x9d", frame[:-1] + b"\x00"):
            with self.assertRaises(ValueError):
                codec.parse_frame(invalid)
        with self.assertRaises(ValueError):
            codec.build_frame(0xA5, 0xB2, 0xC1, "x" * 32767)
