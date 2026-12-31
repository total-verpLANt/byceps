"""
byceps.blueprints.site
~~~~~~~~~~~~~~~~~~~~~~

:Copyright: 2014-2026 Jochen Kupperschmidt
:License: Revised BSD (see `LICENSE` file for details)
"""

from flask import Flask
import structlog
from importlib import util as importlib_util

from byceps.util.framework.blueprint import register_blueprints

from .common import get_common_blueprints

log = structlog.get_logger()


def _has_module(name: str) -> bool:
    """Tell if the module exists; its parent packages may be absent."""
    parts = name.split('.')
    return all(
        importlib_util.find_spec('.'.join(parts[:end]))
        for end in range(1, len(parts) + 1)
    )


def register_site_blueprints(
    app: Flask, *, style_guide_enabled: bool = False
) -> None:
    common_blueprints = get_common_blueprints(
        style_guide_enabled=style_guide_enabled
    )

    blueprints = common_blueprints + [
        ('services.attendance.blueprints.site', '/attendance'),
        ('services.authn.login.blueprints.site', '/authentication'),
        ('services.board.blueprints.site', '/board'),
        (
            'services.external_accounts.discord.blueprints.site',
            '/connected_external_accounts/discord',
        ),
        ('services.consent.blueprints.site', '/consent'),
        ('services.core.blueprints.site', None),
        ('services.dashboard.blueprints.site', '/dashboard'),
        ('services.gallery.blueprints.site', '/galleries'),
        ('services.guest_server.blueprints.site', '/guest_servers'),
        ('services.homepage.blueprints.site', '/'),
        ('services.news.blueprints.site', '/news'),
        ('services.newsletter.blueprints.site', '/newsletter'),
        ('services.orga_team.blueprints.site', '/orgas'),
        ('services.page.blueprints.site', None),
        ('services.party_history.blueprints.site', '/party_history'),
        ('services.chair_planning.blueprints.site', '/chair_planning'),
        ('services.seating.blueprints.site', '/seating'),
        ('services.shop.order.blueprints.site', '/shop'),
        ('services.shop.orders.blueprints.site', '/shop/orders'),
        (
            'services.shop.payment.paypal.blueprints.site',
            '/shop/payment/paypal',
        ),
        (
            'services.shop.payment.stripe.blueprints.site',
            '/shop/payment/stripe',
        ),
        ('services.site.blueprints.site', None),
        ('services.snippet.blueprints.site', None),
        ('services.ticketing.blueprints.site', '/tickets'),
        ('services.timetable.blueprints.site', '/timetable'),
        ('services.tourney.blueprints.site', '/tourneys'),
        ('services.user.avatar.blueprints.site', '/users'),
        ('services.user.creation.blueprints.site', '/users'),
        ('services.user.current.blueprints.site', '/users'),
        ('services.user.email_address.blueprints.site', '/users/email_address'),
        ('services.user.settings.blueprints.site', '/users/me/settings'),
        ('services.user_badge.blueprints.site', '/user_badges'),
        ('services.user_group.blueprints.site', '/user_groups'),
        ('services.user_message.blueprints.site', '/user_messages'),
        ('services.user_profile.blueprints.site', '/users'),
    ]

    if _has_module('byceps.services.lan_tournament.blueprints.site'):
        blueprints.append(
            ('services.lan_tournament.blueprints.site', '/lan-tournaments')
        )
    else:
        log.warning(
            'Module byceps.services.lan_tournament.blueprints.site '
            'is not importable; skipping site blueprints for lan_tournament'
        )

    if _has_module('byceps.services.pizza_delivery.blueprints.site'):
        blueprints.append(('services.pizza_delivery.blueprints.site', '/pizza'))
    else:
        log.warning(
            'Module byceps.services.pizza_delivery.blueprints.site '
            'is not importable; skipping site blueprints for pizza_delivery'
        )

    if _has_module('byceps.services.menu_card.blueprints.site'):
        blueprints.append(('services.menu_card.blueprints.site', '/menu'))
    else:
        log.warning(
            'Module byceps.services.menu_card.blueprints.site '
            'is not importable; skipping site blueprints for menu_card'
        )

    if _has_module('byceps.services.ticket_sale.blueprints.site'):
        blueprints.append(('services.ticket_sale.blueprints.site', None))
    else:
        log.warning(
            'Module byceps.services.ticket_sale.blueprints.site '
            'is not importable; skipping site blueprints for ticket_sale'
        )

    # `onsite` and `projector` need `announcement`.
    has_announcement = _has_module(
        'byceps.services.announcement.blueprints.common.views'
    )
    for package_path, url_prefix in (
        ('services.announcement.blueprints.common', None),
        ('services.onsite.blueprints.site', '/onsite'),
        ('services.projector.blueprints.site', '/projector'),
    ):
        if has_announcement and _has_module(f'byceps.{package_path}.views'):
            blueprints.append((package_path, url_prefix))
        else:
            log.warning(
                'Module is not importable; skipping site blueprints',
                module=f'byceps.{package_path}',
            )

    register_blueprints(app, blueprints)
