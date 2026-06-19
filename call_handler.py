from twilio.twiml.voice_response import VoiceResponse

from models import TenantDirectory


async def handle_inbound_call(form: dict, tenant: TenantDirectory) -> VoiceResponse:
    """Application logic for inbound calls. At this point tenant context is
    already bound, so any Postgres query through AsyncTenantSession and any
    ArangoDB access through tenant_db() is automatically scoped to this tenant.

    Replace this stub with real IVR/AI logic.
    """
    response = VoiceResponse()
    response.say(f"Hello, you have reached tenant {tenant.tenant_id}. Please hold.")
    return response
