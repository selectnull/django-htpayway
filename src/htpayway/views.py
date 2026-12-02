from hmac import compare_digest

from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import render, get_object_or_404
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .models import Transaction
from .forms import SuccessForm, FailureForm, PaymentForm
from .utils import get_payway_class


def begin(request, transaction_id):
    transaction = get_object_or_404(
        Transaction, pk=int(transaction_id), status="created"
    )
    payway = get_payway_class()(
        request=request, transaction=transaction, **transaction.pgw_data()
    )

    form = PaymentForm(initial=payway.pgw_data())
    return render(
        request, "htpayway/begin.html", {"form": form, "form_url": payway.pgw_form_url}
    )


# Signature field order is defined by the gateway protocol.
SUCCESS_FIELDS = (
    "pgw_trace_ref",
    "pgw_transaction_id",
    "pgw_order_id",
    "pgw_amount",
    "pgw_installments",
    "pgw_card_type_id",
)
FAILURE_FIELDS = ("pgw_result_code", "pgw_trace_ref", "pgw_order_id")


@csrf_exempt
@require_POST
def success(request):
    return _callback(request, SuccessForm(request.POST), SUCCESS_FIELDS, "succeeded")


@csrf_exempt
@require_POST
def failure(request):
    return _callback(request, FailureForm(request.POST), FAILURE_FIELDS, "failed")


def _callback(request, form, fields, status):
    if not form.is_valid():
        return HttpResponse(status=400)
    data = form.cleaned_data
    if any(
        len(data[key]) > Transaction._meta.get_field(key).max_length for key in fields
    ):
        return HttpResponse(status=400)

    payway = get_payway_class()()
    expected = payway.calc_incoming_signature([data[key] for key in fields])
    if not compare_digest(expected.encode(), data["pgw_signature"].encode()):
        return HttpResponse(status=403)

    result = None
    succeeded = status == "succeeded"
    with transaction.atomic():
        attempts = list(
            Transaction.objects.select_for_update()
            .filter(pgw_order_id=data["pgw_order_id"])
            .order_by("pk")
        )
        if not attempts:
            return HttpResponse(status=404)
        if succeeded:
            attempts = [tx for tx in attempts if tx.pgw_amount == data["pgw_amount"]]

        repeats = [
            tx
            for tx in attempts
            if tx.status == status
            and tx.response_signature_valid
            and all(getattr(tx, key) == data[key] for key in fields)
        ]
        if not repeats and len(attempts) == 1 and attempts[0].status == "created":
            tx = attempts[0]
            for key in fields:
                setattr(tx, key, data[key])
            if not succeeded:
                tx.pgw_signature = data["pgw_signature"]  # historical failure record
            tx.response_signature_valid = True
            tx.response_received_on = timezone.now()
            tx.status = status
            tx.save()
            result = payway.on_success(tx) if succeeded else payway.on_failure(tx)
        elif len(repeats) != 1:
            # Conflicting result, amount mismatch, or no unambiguous attempt.
            return HttpResponse(status=409)

    if isinstance(result, HttpResponse):
        return result
    template = "htpayway/success.html" if succeeded else "htpayway/failure.html"
    return render(request, template, result)
