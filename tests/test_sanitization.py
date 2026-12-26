"""Repository privacy & PII sanitization tests (both live repo scan and synthetic leak tests)."""

from __future__ import annotations

import unittest
from pathlib import Path

from tools.check_sanitization import scan_directory, scan_text

REPO_ROOT = Path(__file__).resolve().parent.parent


class SanitizationGateTestCase(unittest.TestCase):
    def test_entire_repository_including_scanner_itself_has_zero_pii_findings(self) -> None:
        findings = scan_directory(REPO_ROOT)
        self.assertEqual(findings, [], f"Sensitive PII leaks detected: {findings}")
        # Explicitly verify scanner itself is scannable and passes cleanly
        scanner_text = (REPO_ROOT / "tools" / "check_sanitization.py").read_text(encoding="utf-8")
        self.assertEqual(scan_text(scanner_text, "tools/check_sanitization.py"), [])

    def test_detector_catches_synthetic_sensitive_samples(self) -> None:
        # Construct test payloads dynamically so the test file itself stays clean under repo scan
        samples = [
            ("colon_mac", "gateway_mac=" + ":".join(["12", "34", "56", "78", "9A", "BC"])),
            ("dmac_20hex", "dmac=" + "000100" + "DEADBEEF010A99"),
            ("mainland_phone", "phone=" + "138" + "00138000"),
            ("email", "contact=" + "alice" + "@" + "realmail" + ".cn"),
            ("github_token", "token=" + "ghp_" + "1234567890abcdef123456"),
            ("project_cert", "project_" + "cert=CERT99887766"),
            ("project_cert", '{"project_' + 'cert":"CERT99887766"}'),
            ("home_path_username", "/" + "Users" + "/" + "alice_real/work"),
            ("apartment_unit_code", "address=" + "8" + "栋1单元1603室"),
            ("private_domain", "url=" + "https://" + "ha.myprivatehome" + ".top/api"),
            ("bare_domain", "host=" + "ha.myprivatehome" + ".top"),
            ("bare_domain", "domain=" + "myprivatehome" + ".top"),
            ("real_ipv4", "tailscale_ip=" + ".".join(["100", "75", "12", "34"])),
            ("real_ipv4", "intercom_ip=" + ".".join(["10", "11", "22", "33"])),
        ]
        for expected_rule, line in samples:
            with self.subTest(rule=expected_rule, line=line):
                hits = scan_text(line, "synthetic.txt")
                self.assertTrue(
                    any(h["rule"] == expected_rule for h in hits),
                    f"Expected rule {expected_rule} to flag {line!r}, got {hits}",
                )

    def test_detector_allows_safe_synthetic_placeholders(self) -> None:
        safe_lines = [
            "gatewayMac=020000AABBCC",
            "dmac=00010000000000010A01",
            "phoneNum=1008610086",
            "email=user@example.com",
            "project_cert=YOUR_CERT_PLACEHOLDER",
            "path=/home/user/rishun-bridge",
            "url=https://ha.example.com",
            "lan=192.168.0.3",
        ]
        for line in safe_lines:
            with self.subTest(line=line):
                self.assertEqual(scan_text(line, "safe.txt"), [])


if __name__ == "__main__":
    unittest.main()
