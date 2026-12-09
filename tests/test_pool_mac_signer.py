#!/usr/bin/env python3
"""Check that the Mac signer uses the remote ledger and fails closed."""

from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pool_mac_signer


class RemoteLedgerTest(unittest.TestCase):
    def test_bridge_failure_prevents_reservation(self):
        ledger = pool_mac_signer.RemoteLedger("root@2.31.189.104", Path("/private/key"))
        failure = Mock(returncode=255, stdout="", stderr="connection refused")
        with patch.object(pool_mac_signer.subprocess, "run", return_value=failure):
            with self.assertRaisesRegex(pool_mac_signer.BridgeError, "unavailable"):
                ledger.reserve_payout("CaYjoFRCLksMSGidE83w37xgmeV6bUbUheC",
                                      pool_mac_signer.MINIMUM_ATOMS,
                                      pool_mac_signer.MINIMUM_ATOMS, funded_only=True)

    def test_preview_never_reconciles_or_heartbeats(self):
        ledger = Mock()
        ledger.state_value.return_value = None
        ledger.payouts_to_reconcile.return_value = []
        ledger._snapshot.return_value = {"has_confirmed_sweep": True}
        args = Mock()
        with patch.object(pool_mac_signer, "sweep_one", return_value=None) as sweep, \
             patch.object(pool_mac_signer, "send_one", return_value=None) as payout:
            pool_mac_signer.cycle(ledger, args, preview=True, now=1_700_000_000)
        ledger.call.assert_not_called()
        ledger.close_payout_day.assert_not_called()
        self.assertFalse(sweep.call_args.kwargs["send"])
        self.assertFalse(payout.call_args.kwargs["send"])


if __name__ == "__main__":
    unittest.main()
