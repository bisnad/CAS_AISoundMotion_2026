import unittest

import numpy as np

import clustering_pipeline as cp


class ExcerptLengthTests(unittest.TestCase):
    def test_short_excerpt_reports_usable_interface_length(self):
        for sample_rate, length_ms, required in ((48000, 42, "0.043"),
                                                (44100, 46, "0.047")):
            with self.subTest(sample_rate=sample_rate):
                waveform = np.zeros(sample_rate, dtype=np.float32)
                with self.assertRaises(ValueError) as error:
                    cp.build_excerpts(waveform, sample_rate, length_ms, length_ms)
                self.assertIn(f"at least {required} s in the interface", str(error.exception))

    def test_reported_lengths_are_accepted(self):
        for sample_rate, length_ms in ((48000, 43), (44100, 47)):
            with self.subTest(sample_rate=sample_rate):
                waveform = np.zeros(sample_rate, dtype=np.float32)
                excerpts = cp.build_excerpts(waveform, sample_rate, length_ms, length_ms)
                self.assertGreaterEqual(excerpts.shape[1], cp.N_FFT)


if __name__ == "__main__":
    unittest.main()
