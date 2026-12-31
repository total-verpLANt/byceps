"""
byceps.blueprints.admin
~~~~~~~~~~~~~~~~~~~~~~~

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


def register_admin_blueprints(
    app: Flask,
    *,
    metrics_enabled: bool = False,
    style_guide_enabled: bool = False,
) -> None:
    common_blueprints = get_common_blueprints(
        style_guide_enabled=style_guide_enabled
    )

    blueprints = common_blueprints + [
        ('services.api.blueprints.admin', '/api'),
        ('services.attendance.blueprints.admin', '/attendance'),
        (
            'services.authn.identity_tag.blueprints.admin',
            '/authentication/identity_tags',
        ),
        ('services.authn.login.blueprints.admin', '/authentication'),
        ('services.authz.blueprints.admin', '/authorization'),
        ('services.board.blueprints.admin', '/boards'),
        ('services.brand.blueprints.admin', '/brands'),
        ('services.consent.blueprints.admin', '/consent'),
        ('services.core.blueprints.admin', '/'),
        ('services.dashboard.blueprints.admin', '/dashboard'),
        ('services.demo_data.blueprints.admin', '/demo_data'),
        ('services.gallery.blueprints.admin', '/galleries'),
        ('services.guest_server.blueprints.admin', '/guest_servers'),
        ('services.jobs.blueprints.admin', '/jobs'),
        ('services.language.blueprints.admin', '/languages'),
        ('services.maintenance.blueprints.admin', '/maintenance'),
        ('services.more.blueprints.admin', '/more'),
        ('services.news.blueprints.admin', '/news'),
        ('services.newsletter.blueprints.admin', '/newsletter'),
        ('services.orga.blueprints.admin', '/orgas'),
        ('services.orga_presence.blueprints.admin', '/presence'),
        ('services.orga_team.blueprints.admin', '/orga_teams'),
        ('services.page.blueprints.admin', '/pages'),
        ('services.party.blueprints.admin', '/parties'),
        ('services.chair_planning.blueprints.admin', '/chair_planning'),
        ('services.seating.blueprints.admin', '/seating'),
        ('services.shop.blueprints.admin', None),
        (
            'services.shop.cancellation_request.blueprints.admin',
            '/shop/cancellation_requests',
        ),
        ('services.shop.catalog.blueprints.admin', '/shop/catalogs'),
        ('services.shop.email.blueprints.admin', '/shop/email'),
        ('services.shop.order.blueprints.admin', '/shop/orders'),
        ('services.shop.payment.blueprints.admin', '/shop/payment'),
        ('services.shop.product.blueprints.admin', '/shop/products'),
        ('services.shop.shipping.blueprints.admin', '/shop/shipping'),
        ('services.shop.shop.blueprints.admin', '/shop/shop'),
        ('services.shop.sold_products.blueprints.admin', '/shop/sold_products'),
        ('services.shop.storefront.blueprints.admin', '/shop/storefronts'),
        ('services.site.blueprints.admin', '/sites'),
        ('services.site.navigation.blueprints.admin', '/sites/navigation'),
        ('services.snippet.blueprints.admin', '/snippets'),
        ('services.ticketing.blueprints.admin', '/ticketing'),
        (
            'services.ticketing.category.blueprints.admin',
            '/ticketing/categories',
        ),
        ('services.ticketing.checkin.blueprints.admin', '/ticketing/checkin'),
        ('services.timetable.blueprints.admin', '/timetables'),
        ('services.tourney.blueprints.admin', None),
        ('services.tourney.category.blueprints.admin', '/tourney/categories'),
        ('services.tourney.tourney.blueprints.admin', '/tourney/tourneys'),
        ('services.user.blueprints.admin', '/users'),
        ('services.user_badge.blueprints.admin', '/user_badges'),
        ('services.webhooks.blueprints.admin', '/webhooks'),
        ('services.whereabouts.blueprints.admin', '/whereabouts'),
    ]

    if metrics_enabled:
        blueprints.append(('services.metrics.blueprints.metrics', '/metrics'))

    if _has_module('byceps.services.lan_tournament.blueprints.admin'):
        blueprints.append(
            ('services.lan_tournament.blueprints.admin', '/lan-tournaments')
        )
    else:
        log.warning(
            'Module byceps.services.lan_tournament.blueprints.admin '
            'is not importable; skipping admin blueprints for lan_tournament'
        )

    if _has_module('byceps.services.pizza_delivery.blueprints.admin'):
        blueprints.append(
            ('services.pizza_delivery.blueprints.admin', '/pizza-deliveries')
        )
    else:
        log.warning(
            'Module byceps.services.pizza_delivery.blueprints.admin '
            'is not importable; skipping admin blueprints for pizza_delivery'
        )

    if _has_module('byceps.services.menu_card.blueprints.admin'):
        blueprints.append(
            ('services.menu_card.blueprints.admin', '/menu-cards')
        )
    else:
        log.warning(
            'Module byceps.services.menu_card.blueprints.admin '
            'is not importable; skipping admin blueprints for menu_card'
        )

    # `onsite` and `projector` need `announcement`.
    has_announcement = _has_module(
        'byceps.services.announcement.blueprints.common.views'
    )
    for package_path, url_prefix in (
        ('services.announcement.blueprints.common', None),
        ('services.onsite.blueprints.admin', '/onsite'),
        ('services.projector.blueprints.admin', '/projector'),
    ):
        if has_announcement and _has_module(f'byceps.{package_path}.views'):
            blueprints.append((package_path, url_prefix))
        else:
            log.warning(
                'Module is not importable; skipping admin blueprints',
                module=f'byceps.{package_path}',
            )

    register_blueprints(app, blueprints)
