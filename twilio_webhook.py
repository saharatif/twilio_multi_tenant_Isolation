import os

from fastapi import APIRouter, Request, Response
from twilio.request_validator import RequestValidator
from twilio.twiml.voice_response import VoiceResponse

from tenant_context import reset_tenant_context
from middleware import bind_tenant_from_twilio
from call_handler import handle_inbound_call

router = APIRouter()
_validator = RequestValidator(os.environ.get("TWILIO_AUTH_TOKEN", ""))


async def _verify_twilio_signature(request: Request, form: dict) -> bool:
    """Confirms this request actually came from Twilio.

    IMPORTANT: behind a load balancer, request.url is often the internal
    http:// address, not the public https:// one Twilio signed. Build the
    public URL from PUBLIC_BASE_URL or validation will fail.
    """
    signature = request.headers.get("X-Twilio-Signature", "")
    public_url = os.environ.get("PUBLIC_BASE_URL", "") + request.url.path
    return _validator.validate(public_url, form, signature)


@router.post("/voice/inbound")
async def inbound_call(request: Request):
    form = dict(await request.form())

    # Step 1: prove it's really Twilio before doing anything else.
    if not await _verify_twilio_signature(request, form):
        return Response(status_code=403)

    # Step 2+3: resolve tenant from the dialed number, bind context.
    tenant, token = await bind_tenant_from_twilio(request)
    if tenant is None:
        twiml = VoiceResponse()
        twiml.reject()
        return Response(content=str(twiml), media_type="text/xml")

    try:
        # Step 4: all downstream DB access is now automatically tenant-scoped.
        twiml = await handle_inbound_call(form, tenant)
        return Response(content=str(twiml), media_type="text/xml")
    finally:
        # Step 5: always unbind so context can't linger to the next request.
        reset_tenant_context(token)
