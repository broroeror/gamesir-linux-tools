"""--probe asks unknown family pads three read-only questions. Pads like the
Tarantula 8K answer late while streaming input (up to 8000 reports/s); the old
loop read slowly and took any reply, so a late answer landed under the next
question and the real one read as 'no reply' (#73)."""
import os
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import doctor


class LateStreamingPad:
    """Streams 0x12 input reports and answers each question ~0.15 s late,
    the first copy of each question ignored (as some pads do)."""

    ANSWERS = {0x09: bytes([0x10, 0x0A, 0x30, 0, 0x32, 0, 0x34, 0, 0x39, 0]),
               0x0B: bytes([0x10, 0x0C, 0x01]),
               0x04: bytes([0x10, 0x05, 0x01, 0x00, 0x00, 0x10])}

    def __init__(self):
        self.pending, self.seen = [], set()

    def write(self, data):
        q = data[1]
        if q in self.seen:                       # answers from the second ask on
            self.pending.append((time.time() + 0.15, self.ANSWERS[q]))
        self.seen.add(q)
        return len(data)

    def read(self, n):
        now = time.time()
        if self.pending and self.pending[0][0] <= now:
            return list(self.pending.pop(0)[1]) + [0] * 40
        return [0x12] + [0] * 63                 # the input stream never stops


class ProbeQuestions(unittest.TestCase):
    def test_late_answers_under_a_stream_are_matched_to_their_question(self):
        lines = doctor._family_questions(LateStreamingPad(), wait=0.4)
        self.assertTrue(lines[0].startswith('    firmware (0f 09): 10 0a 30 00 32 00 34 00 39'), lines[0])
        self.assertTrue(lines[1].startswith('    active profile (0f 0b): 10 0c 01'), lines[1])
        self.assertTrue(lines[2].startswith('    read bank 1 @0x0000 x16 (0f 04): 10 05 01 00 00 10'), lines[2])
        self.assertIn('input reports streamed meanwhile', lines[0])

    def test_a_silent_pad_says_no_reply(self):
        class Silent:
            def write(self, d): return len(d)
            def read(self, n): return []
        lines = doctor._family_questions(Silent(), tries=2, wait=0.05)
        self.assertTrue(all(line.endswith('no reply') for line in lines), lines)

    def test_motion_block_is_read_whole_for_the_active_profile(self):
        import controller_profile as profiles

        class Pad:
            def __init__(self): self.out, self.asked = [], []
            def write(self, d):
                self.asked.append(bytes(d[:7]))
                if d[1] == 0x0B:
                    self.out.append([0x10, 0x0C, 3])
                elif len(self.asked) != 2:                # the first read is dropped
                    self.out.append([0x10, 0x05, *d[2:6], *range(d[5]), 0])
                return len(d)
            def read(self, n): return self.out.pop(0) if self.out else []
        pad = Pad()
        real = doctor._ask
        doctor._ask = lambda dev, cmd, want: real(dev, cmd, want, wait=0.05)
        try:
            lines = doctor._motion_block(pad, profiles.G7_8K, 'hidraw0')
        finally:
            doctor._ask = real
        self.assertIn('profile 3', lines[0])
        self.assertTrue(lines[1].startswith('    Aim  @0x03dc: 00 01 02'), lines[1])
        self.assertTrue(lines[2].startswith('    Tilt @0x0405: 00 01 02'), lines[2])
        self.assertEqual(len(lines[1].split(': ')[1].split()), 0x29)
        self.assertTrue(all(a[1] in (0x0B, 0x04) for a in pad.asked))     # reads only


if __name__ == '__main__':
    unittest.main()
