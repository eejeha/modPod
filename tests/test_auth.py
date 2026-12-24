import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from http.client import HTTPConnection
from urllib.parse import urlencode

SERVER = Path(__file__).resolve().parents[1] / "server"
sys.path.insert(0, str(SERVER))
import modpod_auth as auth
spec = importlib.util.spec_from_file_location("gui_auth_test", SERVER / "modpod-gui.py")
gui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gui)


class AuthTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "auth.json"
        self.password = "Lang wachtwoord voor modPod!"
        self.auth = auth.Auth.create(self.path, self.password)

    def test_persistence_rotation_and_expiry(self):
        token = self.auth.issue()
        restored = auth.Auth(self.path)
        self.assertNotIn(self.password, self.path.read_text())
        self.assertTrue(restored.valid(token))
        self.assertTrue(restored.check_password("ej", self.password))
        self.assertFalse(restored.check_password("ej", "verkeerd"))
        self.assertFalse(restored.check_password("other", self.password))
        self.assertFalse(restored.valid(token[:-1] + ("1" if token[-1] != "1" else "0")))
        with patch.object(auth.time, "time", return_value=time.time()+auth.SESSION_SECONDS+1):
            self.assertFalse(restored.valid(token))
        replacement = auth.Auth.create(self.path, "Nieuw lang wachtwoord")
        self.assertFalse(replacement.valid(token))
        self.assertFalse(replacement.check_password("ej", self.password))

    def test_rate_limit(self):
        for _ in range(5):
            self.assertFalse(self.auth.check_password("ej","wrong"))
        self.assertIsNone(self.auth.check_password("ej",self.password))
        with patch.object(auth.time,"monotonic",return_value=time.monotonic()+61):
            self.assertTrue(self.auth.check_password("ej",self.password))

    def test_proxy_login_and_security(self):
        server = gui.ThreadingHTTPServer(("127.0.0.1",0),gui.Handler)
        server.proxy = True
        server.proxy_ip = "127.0.0.1"
        server.auth = self.auth
        server.token = "test-token"
        threading.Thread(target=server.serve_forever,daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        origin = "https://modpod.anna340.nl"
        headers = {"Host":"modpod.anna340.nl","X-Forwarded-Proto":"https"}
        def request(method,path,extra=None,body=None):
            conn = HTTPConnection("127.0.0.1",server.server_port,timeout=5)
            conn.request(method,path,body=body,headers={**headers,**(extra or {})})
            response = conn.getresponse()
            result = response.status,dict(response.getheaders()),response.read().decode()
            conn.close()
            return result
        self.assertIn('autocomplete="current-password"',request("GET","/")[2])
        self.assertEqual(request("GET","/data")[0],401)
        self.assertEqual(request("GET","/",{"X-Forwarded-Proto":"http"})[0],403)
        self.assertEqual(request("GET","/",{"Host":"evil.example"})[0],403)
        form = urlencode(dict(username="ej",password=self.password))
        login_headers = {"Content-Type":"application/x-www-form-urlencoded","Origin":origin}
        self.assertEqual(request("POST","/login",{**login_headers,"Origin":"https://evil.example"},form)[0],403)
        response = request("POST","/login",login_headers,form)
        self.assertEqual(response[0],303)
        cookie = response[1]["Set-Cookie"]
        for flag in ("Secure","HttpOnly","SameSite=Lax","Max-Age=2592000"):
            self.assertIn(flag,cookie)
        session = {"Cookie":cookie.split(";",1)[0]}
        self.assertIn("Muziekserver 3.2",request("GET","/",session)[2])
        self.assertEqual(request("POST","/action",{**session,"Origin":"https://evil.example","X-ModPod":"test-token","Content-Type":"application/json"},"{}")[0],403)
        server.auth = auth.Auth(self.path)
        self.assertIn("Muziekserver 3.2",request("GET","/",session)[2])
        out = request("POST","/logout",{**session,"Origin":origin})
        self.assertEqual(out[0],303)
        self.assertIn("Max-Age=0",out[1]["Set-Cookie"])

if __name__ == "__main__":
    unittest.main()
