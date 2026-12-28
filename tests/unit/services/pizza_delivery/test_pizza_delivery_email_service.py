from datetime import datetime, UTC
from unittest.mock import MagicMock, patch

from byceps.services.pizza_delivery import (
    pizza_delivery_email_service as email_module,
)
from byceps.services.pizza_delivery.models import (
    PizzaDeliveryEntry,
    PizzaDeliveryStatus,
)
from byceps.util.result import Ok


BODY_TEMPLATE = 'Order {number} at {party_name}\n\n{footer}'
SUBJECT_TEMPLATE = '[{party_name}] ({number})'
FOOTER = 'FOOTER-TEXT'


def test_mail_keeps_curly_braces_in_values() -> None:
    message = _send(number='A{1}', party_title='LAN {one} }{')

    assert message.subject == '[LAN {one} }{] (A{1})'
    assert message.body == f'Order A{{1}} at LAN {{one}} }}{{\n\n{FOOTER}'


def test_mail_value_is_not_parsed_as_placeholder() -> None:
    message = _send(number='{footer}', party_title='LAN')

    assert message.subject == '[LAN] ({footer})'
    assert message.body == f'Order {{footer}} at LAN\n\n{FOOTER}'


def _send(*, number: str, party_title: str):
    now = datetime.now(UTC)
    entry = PizzaDeliveryEntry(
        id='entry-id',
        party_id='party-id',
        number=number,
        user_id='user-id',
        status=PizzaDeliveryStatus.DELIVERED,
        created_at=now,
        updated_at=now,
        created_by_id='creator-id',
        delivered_at=now,
    )

    def get_snippet_body(scope, name, language_code):
        if name == email_module.SNIPPET_NAME_BODY:
            return Ok(BODY_TEMPLATE)
        return Ok(SUBJECT_TEMPLATE)

    with patch.multiple(
        email_module,
        brand_service=MagicMock(),
        email_config_service=MagicMock(),
        email_footer_service=MagicMock(),
        email_service=MagicMock(),
        party_service=MagicMock(),
        snippet_service=MagicMock(),
        user_service=MagicMock(),
    ):
        email_module.party_service.get_party.return_value.title = party_title
        email_module.email_config_service.get_config.return_value.sender = None
        email_module.email_footer_service.get_footer.return_value = Ok(FOOTER)
        email_module.user_service.find_email_address.return_value = (
            'guest@example.test'
        )
        email_module.user_service.find_locale.return_value.language = 'en'
        email_module.snippet_service.get_snippet_body.side_effect = (
            get_snippet_body
        )

        email_module.send_notification(entry, entry.party_id)

        (message,), _ = email_module.email_service.enqueue_message.call_args

    return message
