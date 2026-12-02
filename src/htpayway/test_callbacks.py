from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.db import connections
from django.http import HttpResponseRedirect
from django.test import (
    Client,
    TestCase,
    TransactionTestCase,
    override_settings,
    skipUnlessDBFeature,
)

from .models import Transaction
from .tests import CustomPayWay


callback_settings = override_settings(
    ROOT_URLCONF="htpayway.urls",
    HTPAYWAY_CLASS=CustomPayWay,
    TEMPLATES=[
        {"BACKEND": "django.template.backends.django.DjangoTemplates", "APP_DIRS": True}
    ],
)


def pending():
    return Transaction.objects.create(
        pgw_order_id="123", pgw_amount="1099", amount="10.99", status="created"
    )


def payload(outcome, **changes):
    if outcome == "success":
        data = dict(
            pgw_trace_ref="285705",
            pgw_transaction_id="100293110",
            pgw_order_id="123",
            pgw_amount="1099",
            pgw_installments="0",
            pgw_card_type_id="2",
        )
    else:
        data = dict(pgw_result_code="1", pgw_trace_ref="285705", pgw_order_id="123")
    data.update(changes)
    data["pgw_signature"] = CustomPayWay().calc_incoming_signature(data.values())
    return data


@callback_settings
class TestCallbacks(TestCase):
    def setUp(self):
        self.tx = pending()
        self.client = Client(enforce_csrf_checks=True)

    def check_replay(self, outcome, status):
        url = f"/{outcome}/"
        data = payload(outcome)
        with patch.object(
            CustomPayWay, f"on_{outcome}", return_value=HttpResponseRedirect("/done/")
        ) as hook:
            self.assertEqual(self.client.post(url, data).url, "/done/")
            self.tx.refresh_from_db()
            self.assertEqual(self.tx.status, status)
            self.assertTrue(self.tx.response_signature_valid)
            before = Transaction.objects.values().get()
            later = pending()  # A retry must not finalize a newer payment attempt.
            self.assertTemplateUsed(
                self.client.post(url, data), f"htpayway/{outcome}.html"
            )
            self.assertEqual(
                self.client.post(url, {**data, "pgw_signature": "invalid"}).status_code,
                403,
            )
            self.assertEqual(
                self.client.post(
                    url, payload(outcome, pgw_trace_ref="other")
                ).status_code,
                409,
            )
            opposite = "failure" if outcome == "success" else "success"
            self.assertEqual(
                self.client.post(f"/{opposite}/", payload(opposite)).status_code, 409
            )
            hook.assert_called_once_with(self.tx)
            self.assertEqual(Transaction.objects.values().get(pk=self.tx.pk), before)
            later.refresh_from_db()
            self.assertEqual(later.status, "created")

    def test_success_and_replay(self):
        self.check_replay("success", "succeeded")

    def test_failure_and_replay(self):
        self.check_replay("failure", "failed")

    def test_rejections_do_not_write(self):
        before = Transaction.objects.values().get()
        data = payload("success")
        for post, code in [
            ({}, 400),
            ({**data, "pgw_signature": "invalid"}, 403),
            (payload("success", pgw_order_id="absent"), 404),
            (payload("success", pgw_amount="99"), 409),
        ]:
            self.assertEqual(self.client.post("/success/", post).status_code, code)
        self.assertEqual(Transaction.objects.values().get(), before)
        pending()
        self.assertEqual(self.client.post("/success/", data).status_code, 409)
        self.assertEqual(Transaction.objects.filter(status="created").count(), 2)

    def test_hook_failure_rolls_back(self):
        with (
            patch.object(CustomPayWay, "on_success", side_effect=RuntimeError),
            self.assertRaises(RuntimeError),
        ):
            self.client.post("/success/", payload("success"))
        self.tx.refresh_from_db()
        self.assertEqual(self.tx.status, "created")
        self.assertIsNone(self.tx.response_received_on)


@callback_settings
class TestConcurrentCallbacks(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_two_success_returns_call_hook_once(self):
        tx = pending()
        start = Barrier(2)

        def post():
            try:
                start.wait(timeout=10)
                return Client().post("/success/", payload("success")).status_code
            finally:
                connections.close_all()

        with (
            patch.object(CustomPayWay, "on_success", return_value=None) as hook,
            ThreadPoolExecutor(2) as pool,
        ):
            responses = [pool.submit(post) for _ in range(2)]
            self.assertEqual([r.result(timeout=15) for r in responses], [200, 200])
            hook.assert_called_once_with(tx)
