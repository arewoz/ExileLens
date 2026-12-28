"""The updater keeps working when the Windows certificate stores hold expired or missing entries."""

from __future__ import annotations

import hashlib
import inspect
import ssl
import sys
import urllib.error
import urllib.request

import pytest

from exilelens.app.updates.download import DownloadManager
from exilelens.app.updates.github import GitHubReleaseClient
from exilelens import tls

REQUEST = urllib.request.Request("https://example.invalid/releases")


def _certificate_error() -> urllib.error.URLError:
    error = ssl.SSLCertVerificationError(1, "certificate has expired")
    error.verify_code = 10
    return urllib.error.URLError(error)


class _Opener:
    def __init__(self, result: object) -> None:
        self.result = result
        self.calls = 0

    def __call__(self, request, timeout):
        self.calls += 1
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


def _use(monkeypatch: pytest.MonkeyPatch, primary: object, fallback: object) -> tuple[_Opener, _Opener]:
    pair = (_Opener(primary), _Opener(fallback))
    monkeypatch.setattr(tls, "_update_openers", pair)
    return pair


@pytest.mark.parametrize("client", [GitHubReleaseClient, DownloadManager])
def test_update_clients_do_not_use_plain_urlopen(client) -> None:
    assert inspect.signature(client).parameters["opener"].default is tls.open_for_update


def test_a_good_answer_needs_no_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    primary, fallback = _use(monkeypatch, "answer", "other")
    assert tls.open_for_update(REQUEST, timeout=1) == "answer"
    assert (primary.calls, fallback.calls) == (1, 0)


def test_a_rejected_certificate_is_checked_with_the_default_context(monkeypatch: pytest.MonkeyPatch) -> None:
    _, fallback = _use(monkeypatch, _certificate_error(), "answer")
    assert tls.open_for_update(REQUEST, timeout=1) == "answer"
    assert fallback.calls == 1


def test_a_certificate_nobody_accepts_fails_and_the_stores_are_read_again(monkeypatch: pytest.MonkeyPatch) -> None:
    first = _certificate_error()
    _use(monkeypatch, first, _certificate_error())
    with pytest.raises(urllib.error.URLError) as caught:
        tls.open_for_update(REQUEST, timeout=1)
    assert caught.value is first
    assert tls._update_openers == ()


@pytest.mark.parametrize(
    "error",
    [urllib.error.URLError(TimeoutError()), urllib.error.HTTPError(REQUEST.full_url, 403, "limit", None, None)],
)
def test_other_failures_are_not_repeated(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    _, fallback = _use(monkeypatch, error, "answer")
    with pytest.raises(type(error)):
        tls.open_for_update(REQUEST, timeout=1)
    assert fallback.calls == 0


def test_both_update_contexts_verify(monkeypatch: pytest.MonkeyPatch) -> None:
    contexts: list[ssl.SSLContext] = []
    monkeypatch.setattr(tls, "_update_openers", ())
    monkeypatch.setattr(tls, "_https_opener", lambda context: contexts.append(context) or _Opener("answer"))
    tls.open_for_update(REQUEST, timeout=1)
    assert len(contexts) == 2
    for context in contexts:
        assert context.verify_mode == ssl.CERT_REQUIRED
        assert context.check_hostname is True


def test_the_bundled_root_is_isrg_root_x1() -> None:
    der = ssl.PEM_cert_to_DER_cert(tls.ISRG_ROOT_X1)
    assert hashlib.sha256(der).hexdigest() == "96bcec06264976f37460779acf28c5a7cfe8a3c0aae11a8ffcee05c0bddf08c6"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows ROOT store")
def test_windows_context_reads_only_root_and_adds_a_missing_isrg_root(monkeypatch: pytest.MonkeyPatch) -> None:
    bundled = ssl.PEM_cert_to_DER_cert(tls.ISRG_ROOT_X1)
    real = ssl.enum_certificates
    stores: list[str] = []

    def without_isrg(store: str):
        stores.append(store)
        return [row for row in real(store) if row[0] != bundled]

    monkeypatch.setattr(ssl, "enum_certificates", without_isrg)
    context = tls.windows_root_store_context()
    if context is None:
        pytest.skip("ROOT store not usable")
    assert stores == ["ROOT"]
    assert bundled in context.get_ca_certs(binary_form=True)
