import unittest

import numpy as np

import analysis
import clustering_pipeline
from audio_model import Clustering


class PitchClusteringTests(unittest.TestCase):
    def test_clusters_follow_pitch_not_confidence(self):
        cases = (
            ("pitch yin", 100, (220, 440), (0, .02, .05, .1, .15, .2), 2, 0),
            ("pitch pyin", 43, (220, 246.94), (0, .015, .035, .05, .07), 3, 42),
        )
        sample_rate = 48000
        for name, length_ms, frequencies, noise_levels, repeats, seed in cases:
            with self.subTest(feature=name):
                rng = np.random.default_rng(seed)
                t = np.arange(round(sample_rate * length_ms / 1000)) / sample_rate
                excerpts = []
                for frequency in frequencies:
                    for noise in noise_levels:
                        for _ in range(repeats):
                            phase = rng.uniform(0, 6.28)
                            signal = .3 * np.sin(2 * np.pi * frequency * t + phase)
                            excerpts.append((signal + noise * rng.normal(size=t.size)).astype(np.float32))

                pipeline = clustering_pipeline.ClusteringPipeline()
                pipeline.waveform = np.concatenate(excerpts)
                pipeline.sample_rate = sample_rate
                audio, features, _ = pipeline.prepare(None, length_ms, length_ms, [name])
                model = Clustering(audio, features, selected_features=[name])
                model.cluster_count = 2
                model.create_clusters()

                labels = model.cluster_labels.reshape(2, -1)
                self.assertEqual(len(set(labels[0])), 1)
                self.assertEqual(len(set(labels[1])), 1)
                self.assertNotEqual(labels[0, 0], labels[1, 0])

    def test_silence_is_unvoiced_independently_of_other_excerpts(self):
        sample_rate = 48000
        t = np.arange(4800) / sample_rate
        silence = np.zeros_like(t, dtype=np.float32)
        tone = (.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
        for feature in (analysis.pitch_yin, analysis.pitch_pyin):
            with self.subTest(feature=feature.__name__):
                alone = feature(np.stack([silence]), sample_rate)
                together = feature(np.stack([silence, tone]), sample_rate)
                self.assertEqual(alone.shape, (1, 1))
                self.assertEqual(alone[0, 0], 0)
                self.assertEqual(together[0, 0], 0)
                self.assertAlmostEqual(together[1, 0], 57, delta=0.5)


if __name__ == "__main__":
    unittest.main()
