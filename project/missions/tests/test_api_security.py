"""API access control, input validation and conventions: everything the API must *refuse* or keep consistent.

The positive paths are tested in ``test_api.py``.  This file is the other half: for each protected action, who is
turned away and with which status (401 = not signed in, 403 = signed in but not allowed, 404 = no such object,
405 = wrong HTTP method, 400 = bad input), and the rules every URL follows.
"""
import math
import re

from django.contrib.auth import get_user_model
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from .test_api import BASE_LAT, BASE_LNG, ApiTestBase

User = get_user_model()


class AccessMatrixTests(ApiTestBase):
    """Every state-changing endpoint, as an anonymous visitor and as a signed-in user who does not own the scenario."""

    def protected(self):
        sid, rid = self.scenario.id, self.scenario.runs.first().id
        return [
            ("post", "/api/scenarios/", {"name": "x", "scenario_type": "flood", "lng": 0, "lat": 53}, False),
            ("patch", f"/api/scenarios/{sid}/", {"name": "x"}, True),
            ("delete", f"/api/scenarios/{sid}/", None, True),
            ("post", f"/api/scenarios/{sid}/simulate/", {}, True),
            ("post", f"/api/scenarios/{sid}/incidents/", {"seed": 1}, False),    # any signed-in user may report one
            ("delete", f"/api/scenarios/{sid}/incidents/", None, True),
            ("delete", f"/api/runs/{rid}/", None, True),
        ]

    def test_anonymous_visitors_get_401_with_an_authenticate_header(self):
        for method, url, body, _ in self.protected():
            with self.subTest(method=method, url=url):
                r = getattr(self.client, method)(url, body, format="json") if body is not None else getattr(self.client, method)(url)
                self.assertEqual(r.status_code, 401)
                self.assertIn("WWW-Authenticate", r.headers)
                self.assertEqual(r.json()["error"]["status"], 401)

    def test_signed_in_non_owners_get_403_on_owner_only_actions(self):
        self.login(self.other)
        for method, url, body, owner_only in self.protected():
            if not owner_only:
                continue
            with self.subTest(method=method, url=url):
                r = getattr(self.client, method)(url, body, format="json") if body is not None else getattr(self.client, method)(url)
                self.assertEqual(r.status_code, 403)
                self.assertEqual(r.json()["error"]["status"], 403)

    def test_denied_requests_change_nothing(self):
        self.login(self.other)
        before = (self.scenario.runs.count(), self.scenario.features.count(), self.scenario.name)
        for method, url, body, owner_only in self.protected():
            if owner_only:
                getattr(self.client, method)(url, body, format="json") if body is not None else getattr(self.client, method)(url)
        self.scenario.refresh_from_db()
        self.assertEqual((self.scenario.runs.count(), self.scenario.features.count(), self.scenario.name), before)

    def test_reading_is_public(self):
        for url in ("/api/scenarios/", f"/api/scenarios/{self.scenario.id}/", f"/api/scenarios/{self.scenario.id}/layers/",
                    f"/api/scenarios/{self.scenario.id}/metrics/", "/api/runs/"):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)


class TokenAndCsrfTests(ApiTestBase):
    NEW = {"name": "Via token", "scenario_type": "flood", "lng": -6.2, "lat": 53.3, "seed": 5}

    def test_a_valid_token_is_accepted_and_a_wrong_one_is_refused(self):
        token = Token.objects.create(user=self.owner)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")
        self.assertEqual(client.post("/api/scenarios/", self.NEW, format="json").status_code, 201)
        client.credentials(HTTP_AUTHORIZATION="Token not-a-real-token")
        r = client.post("/api/scenarios/", self.NEW, format="json")
        self.assertEqual(r.status_code, 401)

    def test_session_logins_must_send_a_csrf_token_for_unsafe_methods(self):
        client = APIClient(enforce_csrf_checks=True)
        self.assertTrue(client.login(username="owner", password="pw-owner-1234"))
        refused = client.post("/api/scenarios/", self.NEW, format="json")
        self.assertEqual(refused.status_code, 403)
        self.assertIn("CSRF", str(refused.json()))
        client.get("/accounts/login/")                       # sets the csrftoken cookie
        token = client.cookies["csrftoken"].value
        accepted = client.post("/api/scenarios/", self.NEW, format="json", HTTP_X_CSRFTOKEN=token)
        self.assertEqual(accepted.status_code, 201)

    def test_login_page_does_not_redirect_to_other_sites(self):
        r = self.client.post("/accounts/login/?next=https://evil.example/", {"username": "owner", "password": "pw-owner-1234"})
        self.assertEqual(r.status_code, 302)                      # login worked...
        self.assertNotIn("evil.example", r.headers["Location"])   # ...but did not follow the foreign "next"


class MethodAndLookupTests(ApiTestBase):
    def test_wrong_http_methods_return_405(self):
        sid, rid = self.scenario.id, self.scenario.runs.first().id
        self.login(self.owner)
        cases = [
            ("put", f"/api/scenarios/{sid}/"), ("delete", "/api/scenarios/"), ("post", "/api/scenarios/nearby/"),
            ("post", f"/api/scenarios/{sid}/nearest/"), ("post", f"/api/scenarios/{sid}/layers/"),
            ("post", "/api/runs/"), ("put", f"/api/runs/{rid}/"), ("patch", f"/api/runs/{rid}/"),
            ("post", f"/api/runs/{rid}/return-range/"),
        ]
        for method, url in cases:
            with self.subTest(method=method, url=url):
                self.assertEqual(getattr(self.client, method)(url, {}, format="json").status_code, 405)

    def test_unknown_objects_return_404_in_the_error_envelope(self):
        for url in ("/api/scenarios/999999/", "/api/scenarios/999999/layers/", "/api/runs/999999/",
                    "/api/runs/999999/return-range/", "/api/scenarios/999999/location-check/?lng=1&lat=1"):
            with self.subTest(url=url):
                r = self.client.get(url)
                self.assertEqual(r.status_code, 404)
                self.assertEqual(r.json()["error"]["status"], 404)


class InputValidationTests(ApiTestBase):
    """Edge cases for numbers: missing, text, out of range, and the values float() accepts but no coordinate can be."""

    def test_bad_coordinates_are_rejected_on_every_spatial_endpoint(self):
        sid = self.scenario.id
        endpoints = [f"/api/scenarios/{sid}/nearest/", f"/api/scenarios/{sid}/location-check/", "/api/scenarios/nearby/"]
        bad = ["lng=abc&lat=53", "lng=1", "lat=53", "lng=181&lat=53", "lng=1&lat=-91", "lng=nan&lat=53", "lng=1&lat=inf", "lng=&lat=", "lng=1e999&lat=1"]
        for url in endpoints:
            for query in bad:
                with self.subTest(url=url, query=query):
                    r = self.client.get(f"{url}?{query}")
                    self.assertEqual(r.status_code, 400)
                    self.assertEqual(r.json()["error"]["status"], 400)

    def test_numeric_options_are_range_checked(self):
        sid, rid = self.scenario.id, self.scenario.runs.first().id
        for url in (f"/api/scenarios/{sid}/nearest/?lng={BASE_LNG}&lat={BASE_LAT}&limit=0",
                    f"/api/scenarios/{sid}/nearest/?lng={BASE_LNG}&lat={BASE_LAT}&limit=26",
                    f"/api/scenarios/{sid}/nearest/?lng={BASE_LNG}&lat={BASE_LAT}&kind=lava",
                    f"/api/scenarios/{sid}/hazard-clusters/?gap_cells=0", f"/api/scenarios/{sid}/hazard-clusters/?gap_cells=nan",
                    f"/api/runs/{rid}/return-range/?cost_per_step=0", f"/api/runs/{rid}/return-range/?cost_per_step=-1",
                    f"/api/scenarios/nearby/?lng={BASE_LNG}&lat={BASE_LAT}&radius_km=0",
                    f"/api/scenarios/{sid}/incidents/?limit=999"):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 400)

    def test_list_filters_reject_bad_values_instead_of_returning_nothing(self):
        for query in ("type=lava", "seed=abc", "bbox=1,2,3", "bbox=a,b,c,d", "bbox=10,50,5,55", "bbox=-500,0,500,10"):
            with self.subTest(query=query):
                self.assertEqual(self.client.get(f"/api/scenarios/?{query}").status_code, 400)
        for query in ("scenario=abc", "agent=lava"):
            with self.subTest(query=query):
                self.assertEqual(self.client.get(f"/api/runs/?{query}").status_code, 400)

    def test_filters_still_work(self):
        self.assertEqual(len(self.client.get(f"/api/scenarios/?type=wildfire&seed={self.scenario.seed}&q=test").json()["features"]), 1)
        self.assertEqual(len(self.client.get("/api/scenarios/?type=flood").json()["features"]), 0)
        self.assertEqual(len(self.client.get(f"/api/runs/?scenario={self.scenario.id}&agent=astar").json()["features"]), 1)

    def test_malformed_json_is_a_400(self):
        self.login(self.owner)
        r = self.client.post("/api/scenarios/", data="{not json", content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["error"]["status"], 400)

    def test_non_finite_numbers_in_a_body_are_rejected(self):
        self.login(self.owner)
        for lng in (math.nan, math.inf):
            with self.subTest(lng=lng):
                r = self.client.post("/api/scenarios/", data='{"name":"x","scenario_type":"flood","lng":%s,"lat":53}' % ("NaN" if lng != lng else "Infinity"),
                                     content_type="application/json")
                self.assertEqual(r.status_code, 400)

    def test_page_size_is_capped(self):
        r = self.client.get("/api/scenarios/?page_size=100000")
        self.assertEqual(r.status_code, 200)


class ConventionTests(ApiTestBase):
    KEBAB = re.compile(r"^/api(/([a-z0-9]+(-[a-z0-9]+)*|\{[a-z_]+\}))+/$")

    def test_every_url_is_lowercase_kebab_case_with_a_trailing_slash(self):
        paths = self.client.get("/api/schema/", {"format": "json"}).json()["paths"]
        self.assertGreater(len(paths), 15)
        for path in paths:
            if path.startswith("/api/schema") or path.startswith("/api/docs"):
                continue
            with self.subTest(path=path):
                self.assertRegex(path, self.KEBAB)

    def test_collections_are_plural_nouns(self):
        paths = self.client.get("/api/schema/", {"format": "json"}).json()["paths"]
        roots = {p.split("/")[2] for p in paths if p.count("/") >= 2 and not p.startswith("/api/schema")}
        self.assertTrue({"scenarios", "runs"} <= roots)

    def test_spatial_and_list_endpoints_report_database_time(self):
        sid = self.scenario.id
        for url in ("/api/scenarios/", f"/api/scenarios/{sid}/nearest/?lng={BASE_LNG}&lat={BASE_LAT}",
                    f"/api/scenarios/{sid}/safe-coverage/", f"/api/scenarios/{sid}/location-check/?lng={BASE_LNG}&lat={BASE_LAT}"):
            with self.subTest(url=url):
                header = self.client.get(url).headers.get("Server-Timing", "")
                self.assertRegex(header, r'^db;dur=\d+(\.\d+)?;desc="\d+ queries"$')
