"""Synthetic single-call REST pilot tests, with no sockets or credentials."""
from datetime import date, datetime
from decimal import Decimal
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from types import ModuleType

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "probes"))
import probe_massive_rest_pilot as pilot
from mb_market_data.history_stats import SessionSpec
from mb_market_data.observation_overlay import ET

DAY = date(2026,12,8)
KEY = "synthetic-key-never-written-0123456789"


def at(h,m,day=DAY):
    return datetime(day.year,day.month,day.day,h,m,tzinfo=ET)


SESSION = SessionSpec(DAY,at(9,30),at(16,0))
RECEIPT = at(10,0,date(2026,12,10))


def raw():
    pre=pilot._ms(at(9,25))
    reg=pilot._ms(at(9,30))
    return ('{"ticker":"MSFT","status":"OK","adjusted":false,"resultsCount":2,'
            '"results":[{"t":%d,"o":10,"h":12,"l":9,"c":11,"v":0.125001},'
            '{"t":%d,"o":11,"h":12,"l":10,"c":11,"v":100.000001}]}'%(pre,reg)).encode()


class TestMassiveRestPilot(unittest.TestCase):
    def test_plan_exact_completed_day_and_no_auth_in_url(self):
        plan=pilot.request_plan("MSFT",SESSION,at=RECEIPT)
        self.assertEqual(plan["host"],"api.massive.com")
        self.assertEqual(plan["path"],f"/v2/aggs/ticker/MSFT/range/1/minute/{pilot._ms(at(0,0))}/{pilot._ms(at(16,0))-1}?adjusted=false&sort=asc&limit=5000")
        self.assertNotIn("apiKey",plan["path"])
        with self.assertRaises(ValueError):
            pilot.request_plan("MSFT",SESSION,at=at(17,0))
        with self.assertRaises(ValueError):
            pilot.request_plan("MSFT?apiKey=bad",SESSION,at=RECEIPT)

    def test_one_request_retains_raw_exact_values_and_safe_report(self):
        with TemporaryDirectory() as tmp:
            calls=[]
            def fake(path,key):
                calls.append((path,key))
                return 200,raw()
            result=pilot.run_pilot(tmp,"MSFT",SESSION,KEY,clock=lambda:RECEIPT,transport=fake)
            self.assertEqual(len(calls),1)
            self.assertEqual(calls[0][1],KEY)
            self.assertEqual(result["application_requests"],1)
            self.assertEqual(result["result"],"PASS")
            self.assertEqual(result["fractional_minute_bars"],2)
            self.assertEqual(result["direct_regular_volume_micros"],100_000_001)
            self.assertEqual(result["computed_regular_volume"]["value"],100.000001)
            self.assertEqual(result["computed_preopen_volume"]["value"],0.125001)
            folder=Path(result["evidence_folder"])
            self.assertEqual((folder/"raw.json").read_bytes(),raw())
            self.assertEqual(result["raw_sha256"],pilot._sha(raw()))
            rows=json.loads((folder/"normalized-five-minute.json").read_bytes())
            self.assertEqual([r["volume_micros"] for r in rows],[125001,100000001])
            for path in folder.iterdir():
                self.assertNotIn(KEY.encode(),path.read_bytes())

    def test_http_failure_and_transport_exception_are_not_retried_or_leaked(self):
        with TemporaryDirectory() as tmp:
            def fake(path,key):
                return 429,key.encode()
            result=pilot.run_pilot(tmp,"MSFT",SESSION,KEY,clock=lambda:RECEIPT,transport=fake)
            self.assertEqual((result["result"],result["http_status"],result["application_requests"]),("HTTP_ERROR",429,1))
            self.assertFalse((Path(result["evidence_folder"])/"raw.json").exists())
            def broken(path,key):
                raise RuntimeError(key)
            result=pilot.run_pilot(tmp,"MSFT",SESSION,KEY,clock=lambda:RECEIPT,transport=broken)
            self.assertEqual(result["result"],"TRANSPORT_ERROR")
            self.assertNotIn(KEY,json.dumps(result))

    def test_incomplete_empty_and_credential_echo_fail_closed(self):
        with TemporaryDirectory() as tmp:
            incomplete=raw().replace(b'"resultsCount":2',b'"next_url":"https://example.invalid/page","resultsCount":2')
            empty=b'{"ticker":"MSFT","status":"OK","adjusted":false,"resultsCount":0}'
            for body,expected in ((incomplete,"INVALID_RESPONSE_OR_INPUT"),(empty,"NO_NUMERIC_MATCH"),
                                  (KEY.encode(),"UNSAFE_OR_OVERSIZED_RESPONSE")):
                result=pilot.run_pilot(tmp,"MSFT",SESSION,KEY,clock=lambda:RECEIPT,
                                      transport=lambda p,k:(200,body))
                self.assertEqual(result["result"],expected)
                self.assertEqual(result["application_requests"],1)

    def test_transport_uses_bearer_and_does_not_follow_redirect(self):
        with patch.object(pilot.http.client,"HTTPSConnection") as factory:
            connection=factory.return_value
            connection.getresponse.return_value.status=302
            self.assertEqual(pilot.fetch_once("/fixture",KEY),(302,b""))
            factory.assert_called_once_with("api.massive.com",timeout=25)
            connection.request.assert_called_once_with("GET","/fixture",headers={
                "Authorization":"Bearer "+KEY,"Accept":"application/json","Accept-Encoding":"identity"})
            connection.getresponse.assert_called_once()
            connection.close.assert_called_once()

    def test_default_cli_is_plan_only_without_key_prompt_or_transport(self):
        with patch.object(pilot,"load_history_calendar") as calendar, patch.object(pilot,"now",return_value=RECEIPT), \
                patch.object(pilot.getpass,"getpass") as prompt, patch.object(pilot,"run_pilot") as run, \
                patch.object(pilot,"read_massive_key") as reader, patch("builtins.print"):
            calendar.return_value.target=SESSION
            self.assertEqual(pilot.main(["--session-date",str(DAY),"--ecfg","not-read.ecfg"]),0)
            prompt.assert_not_called()
            reader.assert_not_called()
            run.assert_not_called()

    def test_read_only_shared_vault_uses_generic_reader_and_exact_entry(self):
        # Inject the generic reader; no real vault or installed dependency.
        package = ModuleType("mb_tools")
        package.__path__ = []
        module = ModuleType("mb_tools.secure_config")
        module.read_ecfg_value = Mock(return_value=KEY)
        with patch.dict(sys.modules, {"mb_tools":package,"mb_tools.secure_config":module}):
            self.assertEqual(pilot.read_massive_key(Path("shared.ecfg"),"synthetic-password"),KEY)
            module.read_ecfg_value.assert_called_once_with(Path("shared.ecfg"),"MASSIVE_API_KEY","synthetic-password")
            for invalid in (None, "", "key with spaces", True, "abc"+chr(10)+"xyz"):
                module.read_ecfg_value.return_value=invalid
                with self.assertRaises(ValueError):
                    pilot.read_massive_key(Path("shared.ecfg"),"synthetic-password")

    def test_fetch_unlocks_shared_vault_once_and_never_prints_credentials(self):
        with TemporaryDirectory() as tmp:
            vault=Path(tmp)/"shared.ecfg"
            vault.write_bytes(b"synthetic opaque file")
            with patch.object(pilot,"load_history_calendar") as calendar, patch.object(pilot,"now",return_value=RECEIPT), \
                    patch.object(pilot.getpass,"getpass",return_value="synthetic-password") as prompt, \
                    patch.object(pilot,"read_massive_key",return_value=KEY) as reader, \
                    patch.object(pilot,"run_pilot",return_value={"result":"PASS","application_requests":1}) as run, \
                    patch("builtins.print") as printed:
                calendar.return_value.target=SESSION
                self.assertEqual(pilot.main(["--session-date",str(DAY),"--ecfg",str(vault),"--fetch"]),0)
                prompt.assert_called_once_with("Encrypted configuration password (hidden): ")
                reader.assert_called_once_with(vault,"synthetic-password")
                run.assert_called_once_with(pilot.ROOT/"output"/"massive-rest-pilot","MSFT",SESSION,KEY)
                self.assertNotIn(KEY,str(printed.call_args_list))
                self.assertNotIn("synthetic-password",str(printed.call_args_list))
            self.assertEqual(vault.read_bytes(),b"synthetic opaque file")

    def test_missing_vault_refuses_fetch_before_prompt_or_request(self):
        with TemporaryDirectory() as tmp:
            with patch.object(pilot,"load_history_calendar") as calendar, patch.object(pilot,"now",return_value=RECEIPT), \
                    patch.object(pilot.getpass,"getpass") as prompt, patch.object(pilot,"read_massive_key") as reader, \
                    patch.object(pilot,"run_pilot") as run, patch("builtins.print") as printed:
                calendar.return_value.target=SESSION
                for extra in ([],["--ecfg",str(Path(tmp)/"missing.ecfg")]):
                    self.assertEqual(pilot.main(["--session-date",str(DAY),"--fetch",*extra]),1)
                    result=json.loads(printed.call_args.args[0])
                    self.assertEqual((result["stage"],result["application_requests"]),("credentials",0))
                prompt.assert_not_called()
                reader.assert_not_called()
                run.assert_not_called()

    def test_unlock_failure_is_sanitized_and_makes_no_request(self):
        with TemporaryDirectory() as tmp:
            vault=Path(tmp)/"shared.ecfg"
            vault.write_bytes(b"synthetic opaque file")
            with patch.object(pilot,"load_history_calendar") as calendar, patch.object(pilot,"now",return_value=RECEIPT), \
                    patch.object(pilot.getpass,"getpass",return_value="synthetic-password"), \
                    patch.object(pilot,"read_massive_key",side_effect=ValueError(KEY+" synthetic-password")), \
                    patch.object(pilot,"run_pilot") as run, patch("builtins.print") as printed:
                calendar.return_value.target=SESSION
                self.assertEqual(pilot.main(["--session-date",str(DAY),"--ecfg",str(vault),"--fetch"]),1)
                result=json.loads(printed.call_args.args[0])
                self.assertEqual((result["result"],result["stage"],result["application_requests"]),("BLOCKED","credentials",0))
                self.assertNotIn(KEY,str(printed.call_args_list))
                self.assertNotIn("synthetic-password",str(printed.call_args_list))
                run.assert_not_called()
