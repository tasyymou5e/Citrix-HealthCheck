"""Makes one sign-in send a wrong password to the domain once.

"Negotiate" tries Kerberos first. When the domain refuses the password there, the sign-in library goes on with
NTLM, so the domain counts two wrong passwords for one attempt. Here Kerberos is asked first, on its own.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

import spnego
from pypsrp.negotiate import HTTPNegotiateAuth

from app.models import RemoteError, WindowsCredential

WRONG = "The domain refused the user name or password"
# Error numbers of the Kerberos library (krb5.h).
REFUSED = {
    -1765328366: "The account is locked or disabled",
    -1765328361: "The password has expired. Change it, then try again",
    -1765328360: WRONG,  # found by the domain controller
    -1765328353: WRONG,  # found when its answer was opened
}
NO_DOMAIN_CONTROLLER = {
    -1765328230,  # none is known for this domain
    -1765328228,  # none answered
    -1765328164,  # the domain's name could not be found
    -1765328160,  # the name has no domain that Kerberos can use
}


def sign_in_method(credential: WindowsCredential, server: str, service: str) -> str:
    """The method to use when "negotiate" is set. Raises RemoteError "auth" when the domain refuses the account.

    Looking for a domain controller can take many seconds. When none is found the answer is "ntlm", so that the
    sign-in that follows does not look for one again.
    """
    try:
        spnego.client(
            credential.username,
            credential.password.reveal(),
            hostname=server,
            service=service,
            protocol="kerberos",
        )
    except Exception as err:  # noqa: BLE001 - only the numbers below are an answer; NTLM is still possible
        code = getattr(err, "err_code", None)
        if code in REFUSED:
            raise RemoteError("auth", REFUSED[code]) from err
        if code in NO_DOMAIN_CONTROLLER:
            return "ntlm"
    return "negotiate"


def guard(auth: Any, credential: WindowsCredential) -> None:
    """Ask Kerberos first each time a web server wants this sign-in, and not before it answers."""
    if not isinstance(auth, HTTPNegotiateAuth) or auth.auth_provider != "negotiate":
        return
    answer = auth.handle_401

    def handle_401(response: Any, **kwargs: Any) -> Any:
        auth.auth_provider = "negotiate"
        # A server that offers only NTLM or only Kerberos gets one proof anyway.
        if str(kwargs.get("_pypsrp_auth_provider")).casefold() == "negotiate":
            server = urlsplit(response.url).hostname or ""
            auth.auth_provider = sign_in_method(credential, server, "HTTP")
        return answer(response, **kwargs)

    auth.handle_401 = handle_401  # type: ignore[method-assign]
