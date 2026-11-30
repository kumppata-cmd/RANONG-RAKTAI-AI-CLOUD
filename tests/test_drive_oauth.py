"""Google Drive: OAuth-as-user mode selection and quota-error explanation."""
import os
import unittest
from unittest import mock

import sys
import types

import google_drive_sync as gds


def _fake_google_modules(build_ret="OAUTH-SVC"):
    """googleapiclient/google-auth ไม่ได้ติดตั้งในเครื่องทดสอบ → ใส่โมดูลปลอมเท่าที่ google_drive_sync ใช้"""
    mods = {}
    ga = types.ModuleType("googleapiclient"); disc = types.ModuleType("googleapiclient.discovery"); http = types.ModuleType("googleapiclient.http")
    disc.build = mock.Mock(return_value=build_ret)
    http.MediaInMemoryUpload = lambda *a, **k: object()
    ga.discovery, ga.http = disc, http
    g = types.ModuleType("google"); gauth = types.ModuleType("google.auth"); g2 = types.ModuleType("google.oauth2"); gc = types.ModuleType("google.oauth2.credentials")
    gc.Credentials = lambda *a, **k: object()
    gauth.default = lambda scopes=None: (object(), "p")
    g.auth, g.oauth2, g2.credentials = gauth, g2, gc
    mods.update({"googleapiclient": ga, "googleapiclient.discovery": disc, "googleapiclient.http": http,
                 "google": g, "google.auth": gauth, "google.oauth2": g2, "google.oauth2.credentials": gc})
    return mock.patch.dict(sys.modules, mods), disc.build


class DriveModeTests(unittest.TestCase):
    def test_mode_service_account_without_oauth(self):
        with mock.patch.object(gds, "OAUTH_CLIENT_ID", ""), mock.patch.object(gds, "OAUTH_CLIENT_SECRET", ""):
            self.assertEqual(gds.drive_mode(), "service_account")
            self.assertFalse(gds.oauth_configured())

    def test_mode_oauth_when_client_and_token(self):
        with mock.patch.object(gds, "OAUTH_CLIENT_ID", "cid"), mock.patch.object(gds, "OAUTH_CLIENT_SECRET", "sec"):
            gds.set_refresh_token_getter(lambda: "rt-123")
            try:
                self.assertEqual(gds.drive_mode(), "oauth")
                self.assertTrue(gds.oauth_configured())
            finally:
                gds.set_refresh_token_getter(None)
            self.assertEqual(gds.drive_mode(), "service_account")   # no token → SA

    def test_env_refresh_token_wins(self):
        with mock.patch.dict(os.environ, {"GOOGLE_DRIVE_REFRESH_TOKEN": "env-rt"}):
            self.assertEqual(gds._oauth_refresh_token(), "env-rt")


class DriveSelfWiringTests(unittest.TestCase):
    """30 พ.ย. 2569: Drive ❌ 'บางคืน' — worker ที่รัน backup 23:00 ไม่เคย wire getter → ตกไป service account"""

    def setUp(self):
        gds.set_refresh_token_getter(None)
        gds.reset_service()

    def tearDown(self):
        gds.set_refresh_token_getter(None)
        gds.reset_service()

    def test_default_getter_reads_hd_settings_when_not_wired(self):
        with mock.patch.object(gds, "OAUTH_CLIENT_ID", "cid"), mock.patch.object(gds, "OAUTH_CLIENT_SECRET", "sec"), \
                mock.patch("hd_module.blueprint.get_setting_value", return_value="rt-from-db") as g:
            self.assertEqual(gds._oauth_refresh_token(), "rt-from-db")
            self.assertEqual(gds.drive_mode(), "oauth")
            g.assert_called_with("drive_refresh_token", "")

    def test_cached_service_account_is_rebuilt_as_oauth_when_token_appears(self):
        gds._drive_service = object()
        gds._drive_mode = "service_account"
        patch_mods, build = _fake_google_modules()
        with patch_mods, mock.patch.object(gds, "OAUTH_CLIENT_ID", "cid"), mock.patch.object(gds, "OAUTH_CLIENT_SECRET", "sec"), \
                mock.patch("hd_module.blueprint.get_setting_value", return_value="rt-1"):
            self.assertEqual(gds._get_drive_service(), "OAUTH-SVC")
            self.assertEqual(gds._drive_mode, "oauth")
            self.assertTrue(build.called)

    def test_cached_service_kept_when_still_no_token(self):
        gds._drive_service = "SA-SVC"
        gds._drive_mode = "service_account"
        with mock.patch.object(gds, "OAUTH_CLIENT_ID", ""), mock.patch.object(gds, "OAUTH_CLIENT_SECRET", ""):
            self.assertEqual(gds._get_drive_service(), "SA-SVC")

    def test_invalid_grant_explained_and_service_reset(self):
        class RefreshError(Exception):
            pass

        class Files:
            def list(self, **k):
                raise RefreshError("invalid_grant: Token has been expired or revoked.")

        class Svc:
            def files(self):
                return Files()
        gds._drive_service = Svc()
        gds._drive_mode = "oauth"
        patch_mods, _b = _fake_google_modules()
        with patch_mods, mock.patch.object(gds, "DRIVE_ENABLED", True), mock.patch.object(gds, "OAUTH_CLIENT_ID", "cid"), \
                mock.patch.object(gds, "OAUTH_CLIENT_SECRET", "sec"), mock.patch.object(gds, "_oauth_root_cache", "root1"), \
                mock.patch("hd_module.blueprint.get_setting_value", return_value="rt-1"):
            r = gds.upload_path(b"x", "a/b.txt", "text/plain")
        self.assertIn("invalid_grant", r["error"])
        self.assertIn("เชื่อม Google Drive", r["error"])
        self.assertIsNone(gds._drive_service)


if __name__ == "__main__":
    unittest.main()
