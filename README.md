django-htpayway
=======================

Django app for [HT PayWay][payway] (croatian only web) payment gateway
integration.


## Payment callbacks

The success and failure endpoints verify the PayWay signature before changing a
transaction. A verified first return records the result and runs `on_success`
or `on_failure` in the same database transaction. If the hook raises, database
changes are rolled back. Schedule irreversible side effects (such as sending an
email) with `transaction.on_commit()`. On databases that support row locks,
concurrent returns for the same attempt are serialized.

An exact signed repeat renders the standard success or failure template without
running the hook again, even if the first response was a custom redirect.
Malformed returns (400), invalid signatures (403), unknown order IDs (404),
and conflicting or ambiguous returns (409) do not change payment state.

Use a distinct `pgw_order_id` per payment attempt when possible. For a reused
ID, a success return considers only attempts with the signed amount; failure
returns carry no amount. A unique exact repeat is acknowledged first. Otherwise
a return can finalize only a single unambiguous `created` attempt.

[payway]: https://poslovni.ht.hr/payway
