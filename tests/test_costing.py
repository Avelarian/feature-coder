import unittest

from feature_coder.costing import UsageReporter, UsageSnapshot, price_for_model, price_usage


class TestCosting(unittest.TestCase):
    def test_large_4_prices_input_cached_input_and_output_separately(self) -> None:
        cost = price_usage(
            "mistral-large-4-0",
            input_tokens=1_000_000,
            cached_input_tokens=200_000,
            output_tokens=500_000,
        )

        self.assertAlmostEqual(cost, 1.3804)

    def test_documented_large_4_aliases_have_the_same_price(self) -> None:
        expected = price_for_model("mistral-large-4-0")

        self.assertEqual(price_for_model("mistral-large-4"), expected)
        self.assertEqual(price_for_model("mistral-large-latest"), expected)

    def test_unknown_model_fails_loudly(self) -> None:
        with self.assertRaisesRegex(ValueError, "no EUR price configured"):
            price_for_model("unknown-model")

    def test_invalid_cached_usage_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "cached_input_tokens"):
            price_usage(
                "mistral-large-4-0",
                input_tokens=10,
                cached_input_tokens=11,
                output_tokens=0,
            )

    def test_heartbeat_details_contain_attempt_and_run_totals(self) -> None:
        snapshot = UsageSnapshot.create(
            "mistral-large-4-0",
            input_tokens=1_000,
            cached_input_tokens=100,
            output_tokens=500,
            reasoning_tokens=50,
        )
        reporter = UsageReporter("mistral-large-4-0", spent_before_eur=0.25)
        reporter.report(snapshot)

        details = reporter.details()

        self.assertEqual(details["feature_coder_usage"], 1)
        self.assertEqual(details["model"], "mistral-large-4-0")
        self.assertEqual(details["attempt_cost_eur"], snapshot.cost_eur)
        self.assertEqual(details["total_cost_eur"], 0.25 + snapshot.cost_eur)
        self.assertEqual(details["input_tokens"], 1_000)
        self.assertEqual(details["cached_input_tokens"], 100)
        self.assertEqual(details["output_tokens"], 500)
        self.assertEqual(details["reasoning_tokens"], 50)
        self.assertEqual(details["llm_calls"], 1)


if __name__ == "__main__":
    unittest.main()
