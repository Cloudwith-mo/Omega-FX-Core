import json
import os
import tempfile
import unittest

from omega.agent import build_agent
from omega.config.schema import CoreConfig, ExecutionConfig, MarketConfig, RuntimeConfig, TradingConfig
from omega.status.model import validate_status


class SmokeCoreTest(unittest.TestCase):
    def test_smoke_core_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            status_path = os.path.join(tmpdir, "status.json")
            journal_path = os.path.join(tmpdir, "journal.jsonl")

            config = CoreConfig(
                trading=TradingConfig(enabled=False),
                runtime=RuntimeConfig(
                    armed=False,
                    dry_run=True,
                    tick_seconds=1.0,
                    realtime=False,
                    status_file=status_path,
                    journal_file=journal_path,
                    max_ticks=60,
                ),
                execution=ExecutionConfig(mode="dry_run"),
                market=MarketConfig(symbols=["EURUSD"]),
            )

            agent = build_agent(config)
            agent.run(max_ticks=60)

            self.assertEqual(agent.metrics.ticks, 60)
            self.assertTrue(os.path.exists(status_path))
            with open(status_path, "r", encoding="utf-8") as handle:
                status = json.load(handle)
            self.assertTrue(validate_status(status))

            self.assertTrue(os.path.exists(journal_path))
            with open(journal_path, "r", encoding="utf-8") as handle:
                lines = [line.strip() for line in handle if line.strip()]
            self.assertGreater(len(lines), 0)

            order_sent = False
            for line in lines:
                event = json.loads(line)
                if event.get("type") == "order":
                    status_value = event.get("payload", {}).get("status")
                    if status_value in {"submitted", "filled"}:
                        order_sent = True
            self.assertFalse(order_sent)


if __name__ == "__main__":
    unittest.main()
