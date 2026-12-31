import json
from urllib.parse import urlparse

from flask_babel import lazy_gettext
from wtforms import (
    BooleanField,
    DateTimeLocalField,
    Field,
    FileField,
    HiddenField,
    IntegerField,
    SelectField,
    StringField,
    TextAreaField,
)
from wtforms.validators import (
    DataRequired,
    InputRequired,
    Length,
    Optional,
    StopValidation,
    ValidationError,
)

from byceps.services.user import screen_name_validator, user_service
from byceps.util.l10n import LocalizedForm

from byceps.services.lan_tournament import (
    tournament_config_domain_service,
    tournament_details_domain_service,
    tournament_domain_service,
    tournament_request_domain_service,
)
from byceps.services.lan_tournament.form_validators import (
    SafeNumberRange,
    single_line_team_text,
    storable_text,
)
from byceps.services.lan_tournament.models.contestant_type import (
    ContestantType,
)
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.playoff import PlayoffReleaseMode
from byceps.services.lan_tournament.models.score_ordering import ScoreOrdering
from byceps.services.lan_tournament.models.tournament_category import (
    TournamentCategory,
)
from byceps.services.lan_tournament.models.tournament_details import (
    Aggregation,
    CheckinMode,
    NoShowRule,
    ResultKind,
    SeedingMethod,
    SeriesScore,
    SideChoice,
    TieRule,
)


MAX_COUNT = tournament_config_domain_service.MAX_COUNT

# The longest legal table: each value with a sign and ", " after it.
_POINT_TABLE_MAX_LENGTH = tournament_domain_service.MAX_POINT_TABLE_PLACES * (
    len(f'-{tournament_domain_service.MAX_POINTS_PER_PLACE}, ')
)

_LENGTH_MESSAGE = lazy_gettext(
    'At most %(max)d characters – currently %(length)d.'
)


def _strip(value):
    return value.strip() if isinstance(value, str) else value


def _normalize_newlines(value):
    if not isinstance(value, str):
        return value
    return value.replace('\r\n', '\n').replace('\r', '\n')


class _CountField(IntegerField):
    """Integer field whose parse error reads like the wizard's."""

    def process_formdata(self, valuelist):
        try:
            super().process_formdata(valuelist)
        except ValueError as e:
            raise ValueError(lazy_gettext('Whole numbers from 1 only.')) from e


def _stop_on_parse_error(form, field):
    """Keep the parse error alone; range checks need a parsed value."""
    if field.data is None and field.errors:
        raise StopValidation


def min_above_max_error(form, field, min_field_name):
    """Return the message if the min field's value exceeds the max's."""
    min_field = getattr(form, min_field_name)
    if (
        field.data is not None
        and min_field.data is not None
        and min_field.data > field.data
    ):
        return lazy_gettext(
            'Must be at least "%(other)s" (%(n)s).',
            other=str(min_field.label.text),
            n=min_field.data,
        )
    return None


def _validate_min_not_above_max(form, field, min_field_name):
    message = min_above_max_error(form, field, min_field_name)
    if message is not None:
        raise ValidationError(message)


def _detail_label(name: str):
    return lazy_gettext(
        tournament_details_domain_service.PUBLIC_DETAIL_LABELS[name]
    )


def _detail_select(name: str, enum_class) -> SelectField:
    labels = tournament_details_domain_service.PUBLIC_DETAIL_CHOICE_LABELS
    return SelectField(
        _detail_label(name),
        validators=[Optional()],
        choices=[('', lazy_gettext('– select –'))]
        + [(member.name, lazy_gettext(labels[member])) for member in enum_class],
    )


def _coerce_best_of(value) -> int | None:
    return None if value in (None, '') else int(value)


def _best_of_select(name: str) -> SelectField:
    return SelectField(
        _detail_label(name),
        validators=[Optional()],
        coerce=_coerce_best_of,
        choices=[('', lazy_gettext('– select –'))]
        + [
            (number, str(number))
            for number in tournament_details_domain_service.BEST_OF_CHOICES
        ],
    )


def _detail_number(label) -> IntegerField:
    return IntegerField(label, [Optional()])


def _detail_time(name: str) -> DateTimeLocalField:
    return DateTimeLocalField(
        _detail_label(name),
        validators=[
            Optional(),
            tournament_request_domain_service.year_in_range_validator,
        ],
    )


def _detail_text(label, field_class, max_length: int, filter_) -> Field:
    return field_class(
        label,
        filters=[filter_],
        validators=[
            Optional(),
            Length(max=max_length, message=_LENGTH_MESSAGE),
            storable_text,
        ],
    )


def _get_contestant_type_choices() -> list[tuple[str, str]]:
    return [
        ('', lazy_gettext('– select –')),
        (ContestantType.SOLO.name, lazy_gettext('Solo')),
        (ContestantType.TEAM.name, lazy_gettext('Team')),
    ]


def _get_game_format_choices() -> list[tuple[str, str]]:
    return [
        ('', lazy_gettext('– select –')),
        (GameFormat.ONE_V_ONE.name, GameFormat.ONE_V_ONE.label),
        (GameFormat.FREE_FOR_ALL.name, GameFormat.FREE_FOR_ALL.label),
        (GameFormat.HIGHSCORE.name, GameFormat.HIGHSCORE.label),
    ]


def _get_elimination_mode_choices() -> list[tuple[str, str]]:
    return [
        ('', lazy_gettext('– select –')),
        (
            EliminationMode.SINGLE_ELIMINATION.name,
            lazy_gettext('Single Elimination'),
        ),
        (
            EliminationMode.DOUBLE_ELIMINATION.name,
            lazy_gettext('Double Elimination'),
        ),
        (EliminationMode.ROUND_ROBIN.name, lazy_gettext('Round Robin')),
        (EliminationMode.NONE.name, lazy_gettext('None')),
    ]


def _get_score_ordering_choices() -> list[tuple[str, str]]:
    return [
        ('', lazy_gettext('– select –')),
        (ScoreOrdering.HIGHER_IS_BETTER.name, lazy_gettext('Higher is better')),
        (ScoreOrdering.LOWER_IS_BETTER.name, lazy_gettext('Lower is better')),
    ]


# The form names one category; the lists use the plural labels.
_CATEGORY_CHOICE_LABELS = {
    TournamentCategory.MAIN: lazy_gettext('Main tournament'),
    TournamentCategory.FUN: lazy_gettext('Fun tournament'),
}


class _BaseForm(LocalizedForm):
    use_bracket_reset = BooleanField(
        lazy_gettext('Grand-final reset'), default=True
    )
    # A missing checkbox posts nothing: without this marker, the value
    # is not on the page.
    has_bracket_reset = BooleanField()
    category = SelectField(
        lazy_gettext('Category'),
        validators=[
            InputRequired(
                message=lazy_gettext('Please choose a valid tournament category.')
            )
        ],
        choices=lambda: [
            (
                category.value,
                _CATEGORY_CHOICE_LABELS.get(category, category.label),
            )
            for category in TournamentCategory
        ],
        default=TournamentCategory.MAIN.value,
    )
    name = StringField(
        lazy_gettext('Name'),
        filters=[_strip],
        validators=[
            DataRequired(message=lazy_gettext('Please enter a name.')),
            Length(
                max=tournament_config_domain_service.MAX_NAME_LENGTH,
                message=_LENGTH_MESSAGE,
            ),
            storable_text,
        ],
    )
    game = StringField(
        lazy_gettext('Game'),
        [
            Optional(),
            Length(
                max=tournament_config_domain_service.MAX_GAME_LENGTH,
                message=_LENGTH_MESSAGE,
            ),
            storable_text,
        ],
    )
    description = TextAreaField(
        lazy_gettext('Description'),
        [
            Optional(),
            Length(
                max=tournament_config_domain_service.MAX_TEXT_LENGTH,
                message=_LENGTH_MESSAGE,
            ),
            storable_text,
        ],
        filters=[_normalize_newlines],
    )
    image_url = StringField(
        lazy_gettext('Image URL'),
        [Optional(), Length(max=256), storable_text],
    )
    ruleset = TextAreaField(
        lazy_gettext('Ruleset'),
        [
            Optional(),
            Length(
                max=tournament_config_domain_service.MAX_TEXT_LENGTH,
                message=_LENGTH_MESSAGE,
            ),
            storable_text,
        ],
        filters=[_normalize_newlines],
    )
    start_time = DateTimeLocalField(
        lazy_gettext('Start of play'),
        validators=[
            Optional(),
            tournament_request_domain_service.year_in_range_validator,
        ],
    )
    contestant_type = SelectField(
        lazy_gettext('Contestant type'), validators=[Optional()]
    )
    game_format = SelectField(
        lazy_gettext('Game format'), validators=[Optional()]
    )
    elimination_mode = SelectField(
        lazy_gettext('Elimination mode'), validators=[Optional()]
    )
    score_ordering = SelectField(
        lazy_gettext('Score ordering'), validators=[Optional()]
    )
    min_players = _CountField(
        lazy_gettext('Min. players'),
        [
            Optional(),
            _stop_on_parse_error,
            SafeNumberRange(
                min=1, message=lazy_gettext('Whole numbers from 1 only.')
            ),
            SafeNumberRange(
                max=MAX_COUNT, message=lazy_gettext('At most %(max)s.')
            ),
        ],
    )
    max_players = _CountField(
        lazy_gettext('Max. players'),
        [
            Optional(),
            _stop_on_parse_error,
            SafeNumberRange(
                min=1, message=lazy_gettext('Whole numbers from 1 only.')
            ),
            SafeNumberRange(
                max=MAX_COUNT, message=lazy_gettext('At most %(max)s.')
            ),
        ],
    )
    min_teams = _CountField(
        lazy_gettext('Min. teams'),
        [
            Optional(),
            _stop_on_parse_error,
            SafeNumberRange(
                min=1, message=lazy_gettext('Whole numbers from 1 only.')
            ),
            SafeNumberRange(
                max=MAX_COUNT, message=lazy_gettext('At most %(max)s.')
            ),
        ],
    )
    max_teams = _CountField(
        lazy_gettext('Max. teams'),
        [
            Optional(),
            _stop_on_parse_error,
            SafeNumberRange(
                min=1, message=lazy_gettext('Whole numbers from 1 only.')
            ),
            SafeNumberRange(
                max=MAX_COUNT, message=lazy_gettext('At most %(max)s.')
            ),
        ],
    )
    min_players_in_team = _CountField(
        lazy_gettext('Min. players per team'),
        [
            Optional(),
            _stop_on_parse_error,
            SafeNumberRange(
                min=1, message=lazy_gettext('Whole numbers from 1 only.')
            ),
            SafeNumberRange(
                max=MAX_COUNT, message=lazy_gettext('At most %(max)s.')
            ),
        ],
    )
    max_players_in_team = _CountField(
        lazy_gettext('Max. players per team'),
        [
            Optional(),
            _stop_on_parse_error,
            SafeNumberRange(
                min=1, message=lazy_gettext('Whole numbers from 1 only.')
            ),
            SafeNumberRange(
                max=MAX_COUNT, message=lazy_gettext('At most %(max)s.')
            ),
        ],
    )
    coin_cost = _CountField(
        lazy_gettext('Coins per person'),
        validators=[
            Optional(),
            SafeNumberRange(
                min=0, max=tournament_config_domain_service.MAX_COIN_COST
            ),
        ],
        default=0,
    )
    point_table = StringField(
        lazy_gettext('Points by place'),
        [Optional(), Length(max=_POINT_TABLE_MAX_LENGTH)],
    )
    group_size_min = IntegerField(
        lazy_gettext('Min. lobby size'),
        [
            Optional(),
            _stop_on_parse_error,
            SafeNumberRange(min=2, message=lazy_gettext('At least 2.')),
            SafeNumberRange(
                max=MAX_COUNT, message=lazy_gettext('At most %(max)s.')
            ),
        ],
    )
    group_size_max = IntegerField(
        lazy_gettext('Max. lobby size'),
        [
            Optional(),
            _stop_on_parse_error,
            SafeNumberRange(min=2, message=lazy_gettext('At least 2.')),
            SafeNumberRange(
                max=tournament_domain_service.MAX_LOBBY_SIZE,
                message=lazy_gettext('At most %(max)s.'),
            ),
        ],
    )
    advancement_count = IntegerField(
        lazy_gettext('Through per lobby'),
        [
            Optional(),
            _stop_on_parse_error,
            SafeNumberRange(min=1),
            SafeNumberRange(
                max=MAX_COUNT, message=lazy_gettext('At most %(max)s.')
            ),
        ],
    )
    points_carry_to_losers = BooleanField(
        lazy_gettext('Points carry to losers pool'),
    )
    playoff_enabled = BooleanField(lazy_gettext('Add playoff phase'))
    playoff_group_count = _CountField(
        lazy_gettext('Number of groups'),
        [
            Optional(),
            _stop_on_parse_error,
            SafeNumberRange(
                min=1, message=lazy_gettext('Whole numbers from 1 only.')
            ),
            SafeNumberRange(
                max=tournament_domain_service.MAX_PLAYOFF_GROUP_COUNT,
                message=lazy_gettext('At most %(max)s.'),
            ),
        ],
    )
    playoff_qualifiers_per_group = _CountField(
        lazy_gettext('Through per group'),
        [
            Optional(),
            _stop_on_parse_error,
            SafeNumberRange(
                min=1, message=lazy_gettext('Whole numbers from 1 only.')
            ),
            SafeNumberRange(
                max=MAX_COUNT, message=lazy_gettext('At most %(max)s.')
            ),
        ],
    )
    playoff_qualifier_count = _CountField(
        lazy_gettext('Qualifying places'),
        [
            Optional(),
            _stop_on_parse_error,
            SafeNumberRange(
                min=1, message=lazy_gettext('Whole numbers from 1 only.')
            ),
            SafeNumberRange(
                max=MAX_COUNT, message=lazy_gettext('At most %(max)s.')
            ),
        ],
    )
    playoff_elimination_mode = SelectField(
        lazy_gettext('Playoff mode'),
        choices=[
            ('', lazy_gettext('– select –')),
            (
                EliminationMode.SINGLE_ELIMINATION.name,
                lazy_gettext('Single knockout'),
            ),
            (
                EliminationMode.DOUBLE_ELIMINATION.name,
                lazy_gettext('Double knockout'),
            ),
        ],
        validators=[Optional()],
    )
    playoff_release_mode = SelectField(
        lazy_gettext('Release mode'),
        choices=[
            ('', lazy_gettext('– select –')),
            (PlayoffReleaseMode.AUTOMATIC.name, lazy_gettext('Automatic')),
            (PlayoffReleaseMode.MANUAL.name, lazy_gettext('Manual')),
        ],
        validators=[Optional()],
    )

    @staticmethod
    def validate_max_players(form, field):
        _validate_min_not_above_max(form, field, 'min_players')

    @staticmethod
    def validate_max_teams(form, field):
        _validate_min_not_above_max(form, field, 'min_teams')

    @staticmethod
    def validate_max_players_in_team(form, field):
        _validate_min_not_above_max(form, field, 'min_players_in_team')

    def set_contestant_type_choices(self):
        self.contestant_type.choices = _get_contestant_type_choices()

    def set_game_format_choices(self):
        self.game_format.choices = _get_game_format_choices()

    def set_elimination_mode_choices(self):
        self.elimination_mode.choices = _get_elimination_mode_choices()

    def set_score_ordering_choices(self):
        self.score_ordering.choices = _get_score_ordering_choices()


class _ImageFieldsMixin:
    image_id = HiddenField()
    image = FileField(lazy_gettext('Tournament image'))
    image_alt_text = StringField(
        lazy_gettext('Image description'),
        filters=[_strip],
        validators=[Optional(), Length(max=200), storable_text],
    )


class _DetailsFieldsMixin:
    """One field per `TournamentDetails` field."""

    # Set if the detail fields are on the page.
    has_details = BooleanField()
    # Set if the sign-up and waitlist switches are on the page.
    has_signup_switches = BooleanField()

    seeding_method = _detail_select('seeding_method', SeedingMethod)
    participation_prizes = BooleanField(_detail_label('participation_prizes'))

    max_substitutes = _detail_number(lazy_gettext('Substitutes'))
    team_search = BooleanField(lazy_gettext('Offer team search'))
    waitlist_enabled = BooleanField(
        lazy_gettext('Enable waitlist'), default=True
    )
    waitlist_auto_promote = BooleanField(
        lazy_gettext('Move up automatically'), default=True
    )

    best_of = _best_of_select('best_of')
    best_of_semifinal = _best_of_select('best_of_semifinal')
    best_of_final = _best_of_select('best_of_final')
    best_of_third_place = _best_of_select('best_of_third_place')
    consolation_round = BooleanField(_detail_label('consolation_round'))
    map_pool = _detail_text(
        _detail_label('map_pool'),
        TextAreaField,
        tournament_details_domain_service.MAX_MAP_POOL_LENGTH,
        _normalize_newlines,
    )
    side_choice = _detail_select('side_choice', SideChoice)
    map_veto = BooleanField(_detail_label('map_veto'))

    # Set if the connector switch is on the page.
    has_tmt2_enabled = BooleanField()
    tmt2_enabled = BooleanField(
        lazy_gettext('Assign CS2 servers automatically (TMT2)')
    )
    tmt2_series_score = SelectField(
        lazy_gettext('Result of a series'),
        validators=[Optional()],
        choices=[
            (
                SeriesScore.MAPS.name,
                lazy_gettext('Maps won, for example 2 : 1'),
            ),
            (
                SeriesScore.ROUNDS.name,
                lazy_gettext('Rounds won, for example 35 : 32'),
            ),
        ],
    )
    tmt2_first_step_minutes = _detail_number(
        lazy_gettext('Time for the first veto step (minutes)')
    )
    tmt2_step_seconds = _detail_number(
        lazy_gettext('Time for each further step (seconds)')
    )
    tmt2_ready_alert_minutes = _detail_number(
        lazy_gettext('Inform the orgas after (minutes)')
    )

    result_kind = _detail_select('result_kind', ResultKind)
    attempts = _detail_number(_detail_label('attempts'))
    aggregation = _detail_select('aggregation', Aggregation)
    submission_deadline = _detail_time('submission_deadline')
    tie_rule = _detail_select('tie_rule', TieRule)
    screenshot_required = BooleanField(_detail_label('screenshot_required'))
    orga_verification = BooleanField(_detail_label('orga_verification'))

    planned_end = DateTimeLocalField(
        lazy_gettext('Desired end'),
        validators=[
            Optional(),
            tournament_request_domain_service.year_in_range_validator,
        ],
    )
    match_minutes = _detail_number(lazy_gettext('Minutes per match'))
    changeover_minutes = _detail_number(
        lazy_gettext('Changeover time (minutes)')
    )
    parallel_matches = _detail_number(lazy_gettext('Parallel matches'))
    playoff_break_minutes = _detail_number(
        lazy_gettext('Break before playoffs (minutes)')
    )
    registration_opens_at = _detail_time('registration_opens_at')
    registration_closes_at = _detail_time('registration_closes_at')
    checkin_opens_at = _detail_time('checkin_opens_at')
    checkin_closes_at = _detail_time('checkin_closes_at')
    checkin_mode = _detail_select('checkin_mode', CheckinMode)
    no_show_rule = _detail_select('no_show_rule', NoShowRule)
    late_signup = BooleanField(_detail_label('late_signup'))
    reminders = BooleanField(lazy_gettext('Enable reminders'))
    onsite_only = BooleanField(_detail_label('onsite_only'))

    contact = _detail_text(
        _detail_label('contact'),
        StringField,
        tournament_details_domain_service.MAX_SHORT_TEXT_LENGTH,
        _strip,
    )
    discord = _detail_text(
        _detail_label('discord'),
        StringField,
        tournament_details_domain_service.MAX_SHORT_TEXT_LENGTH,
        _strip,
    )
    internal_notes = _detail_text(
        lazy_gettext('Internal notes'),
        TextAreaField,
        tournament_details_domain_service.MAX_NOTES_LENGTH,
        _normalize_newlines,
    )


class TournamentCreateForm(_DetailsFieldsMixin, _ImageFieldsMixin, _BaseForm):
    # Set by `create_form` when opened from an accepted tournament
    # request (`?from_request=<uuid>`); read back by `create`, which
    # passes it to `tournament_service.create_tournament` to link the
    # tournament to that request in the same transaction.
    from_request_id = HiddenField()
    submission_token = HiddenField()
    orga_screen_names = StringField(
        lazy_gettext('Tournament orgas'), filters=[_strip]
    )
    save_as_template = BooleanField(lazy_gettext('Save as template'))
    draft_id = HiddenField()
    draft_version = HiddenField()

    @staticmethod
    def validate_image_url(form, field):
        # Mirrors `tournament_service._validate_image_url`.
        if not field.data:
            return

        try:
            parsed = urlparse(field.data)
            valid = parsed.scheme in ('http', 'https') and bool(parsed.netloc)
        except ValueError:
            valid = False

        if not valid:
            raise ValidationError(
                lazy_gettext(
                    'Only complete http or https addresses, '
                    'e.g. https://example.org/image.png'
                )
            )


class TournamentImportForm(LocalizedForm):
    config_file = FileField(lazy_gettext('Configuration file'))
    config_document = HiddenField()
    submission_token = HiddenField()
    image = FileField(lazy_gettext('Tournament image'))
    image_alt_text = StringField(
        lazy_gettext('Image description'),
        filters=[_strip],
        validators=[Optional(), Length(max=200), storable_text],
    )


class TournamentUpdateForm(
    _DetailsFieldsMixin, _ImageFieldsMixin, _BaseForm
):
    # Hashes of the stored settings the page was opened with.
    settings_fingerprint = HiddenField()


class TeamCreateForm(LocalizedForm):
    captain = StringField(
        lazy_gettext('Captain'),
        [
            InputRequired(),
            Length(
                min=screen_name_validator.MIN_LENGTH,
                max=screen_name_validator.MAX_LENGTH,
            ),
        ],
    )
    name = StringField(
        lazy_gettext('Name'),
        [
            InputRequired(),
            Length(max=80),
            storable_text,
            single_line_team_text,
        ],
    )
    tag = StringField(
        lazy_gettext('Tag'),
        [
            Optional(),
            Length(max=20),
            storable_text,
            single_line_team_text,
        ],
    )
    description = TextAreaField(
        lazy_gettext('Description'),
        [Optional(), Length(max=2000), storable_text],
    )
    image_url = StringField(
        lazy_gettext('Image URL'),
        [Optional(), Length(max=256), storable_text],
    )
    join_code = StringField(
        lazy_gettext('Join code'),
        [Optional(), Length(max=80), storable_text],
    )

    @staticmethod
    def validate_captain(form, field):
        screen_name = field.data.strip()

        if not screen_name_validator.contains_only_valid_chars(screen_name):
            raise ValidationError(lazy_gettext('Contains invalid characters.'))

        user = user_service.find_user_by_screen_name(screen_name)
        if user is None:
            raise ValidationError(lazy_gettext('Unknown username'))

        field.data = screen_name  # keep string for re-render
        form.captain_user = user  # stash resolved User on the form


class TeamCreateRestartForm(TeamCreateForm):
    confirm_restart = BooleanField(
        lazy_gettext('I understand that the tournament will be restarted.'),
        [DataRequired()],
    )
    reason = TextAreaField(
        lazy_gettext('Reason'),
        [InputRequired(), Length(max=500), storable_text],
    )


class AddParticipantForm(LocalizedForm):
    screen_name = StringField(
        lazy_gettext('Screen name'),
        [
            InputRequired(),
            Length(
                min=screen_name_validator.MIN_LENGTH,
                max=screen_name_validator.MAX_LENGTH,
            ),
        ],
    )

    @staticmethod
    def validate_screen_name(form, field):
        screen_name = field.data.strip()

        if not screen_name_validator.contains_only_valid_chars(screen_name):
            raise ValidationError(lazy_gettext('Contains invalid characters.'))

        user = user_service.find_user_by_screen_name(screen_name)
        if user is None:
            raise ValidationError(lazy_gettext('Unknown username'))

        field.data = screen_name  # keep string for re-render
        form.user = user  # stash resolved User on the form


class TeamUpdateForm(LocalizedForm):
    name = StringField(
        lazy_gettext('Name'), [InputRequired(), Length(max=80), storable_text]
    )
    tag = StringField(
        lazy_gettext('Tag'), [Optional(), Length(max=20), storable_text]
    )
    description = TextAreaField(
        lazy_gettext('Description'),
        [Optional(), Length(max=2000), storable_text],
    )
    image_url = StringField(
        lazy_gettext('Image URL'),
        [Optional(), Length(max=256), storable_text],
    )
    join_code = StringField(
        lazy_gettext('Join code'),
        [Optional(), Length(max=80), storable_text],
    )


class TransferCaptainForm(LocalizedForm):
    new_captain = SelectField(lazy_gettext('New captain'), [InputRequired()])


class AddTeamMemberForm(LocalizedForm):
    screen_name = StringField(
        lazy_gettext('Screen name'),
        [
            InputRequired(),
            Length(
                min=screen_name_validator.MIN_LENGTH,
                max=screen_name_validator.MAX_LENGTH,
            ),
        ],
    )

    @staticmethod
    def validate_screen_name(form, field):
        screen_name = field.data.strip()

        if not screen_name_validator.contains_only_valid_chars(screen_name):
            raise ValidationError(lazy_gettext('Contains invalid characters.'))

        user = user_service.find_user_by_screen_name(screen_name)
        if user is None:
            raise ValidationError(lazy_gettext('Unknown username'))

        field.data = screen_name
        form.user = user


class TournamentOrgaAssignForm(LocalizedForm):
    screen_name = StringField(
        lazy_gettext('Username'),
        [InputRequired(), Length(max=80), storable_text],
    )
    duties = StringField(
        lazy_gettext('Duties'),
        [Optional(), Length(max=200), storable_text],
    )


class MatchCorrectionForm(LocalizedForm):
    """Validate the non-score fields of a result correction.

    The view parses the `corrected_score_<contestant key>` fields itself.
    """

    reason = TextAreaField(
        lazy_gettext('Reason'),
        validators=[InputRequired(), Length(max=2000), storable_text],
    )
    ack_critical = BooleanField(
        lazy_gettext(
            'I acknowledge that the confirmed downstream matches '
            'listed above will be retracted and their scores cleared.'
        ),
        validators=[Optional()],
    )


class MatchUnconfirmForm(LocalizedForm):
    reason = TextAreaField(
        lazy_gettext('Reason'),
        validators=[InputRequired(), Length(max=2000), storable_text],
    )


class CoinOverbookForm(LocalizedForm):
    """Carry the admin acknowledgement of a coin overbooking.

    Both fields are optional: the page shows them only while the party
    runs coins, and the service refuses an overbooking without them.
    """

    ack_coin_overbook = BooleanField(
        lazy_gettext('Confirm the coin overbooking'),
        validators=[Optional()],
    )
    coin_overbook_reason = TextAreaField(
        lazy_gettext('Reason for the coin overbooking'),
        validators=[Optional(), Length(max=500), storable_text],
    )


class WaitlistActionForm(LocalizedForm):
    reason = TextAreaField(
        lazy_gettext('Reason'),
        validators=[InputRequired(), Length(max=2000), storable_text],
    )


class SubstitutionActionForm(LocalizedForm):
    """Carry the reason of a review decision.

    Only a refusal or a return needs one: the view checks that, because
    an approval shares the field.
    """

    reason = TextAreaField(
        lazy_gettext('Reason'),
        validators=[Optional(), Length(max=2000), storable_text],
    )


class InsertSubstituteForm(AddTeamMemberForm):
    outgoing_participant_id = SelectField(
        lazy_gettext('Original player'), [InputRequired()]
    )
    reason = TextAreaField(
        lazy_gettext('Reason'),
        validators=[InputRequired(), Length(max=2000), storable_text],
    )


class TournamentRequestRejectForm(LocalizedForm):
    reason = TextAreaField(
        lazy_gettext('Reason'),
        [
            InputRequired(),
            Length(
                max=2000,
                message=lazy_gettext(
                    'The reason must not exceed 2000 characters.'
                ),
            ),
        ],
    )

    @staticmethod
    def validate_reason(form, field):
        """Mirror `tournament_request_service.reject_request`'s check.

        Without this, a reason containing a disallowed control
        character (NUL foremost) only fails once it reaches the
        service, at which point the view's form-error re-render path
        is the one preserving the submitted text -- so the same check
        belongs here too, with the identical message, rather than the
        request only failing downstream.
        """
        if field.data is not None and (
            tournament_request_domain_service.contains_disallowed_control_char(
                field.data
            )
        ):
            raise ValidationError(
                lazy_gettext('The reason must not contain control characters.')
            )


_REQUEST_ELIMINATION_MODE_LABELS = {
    EliminationMode.SINGLE_ELIMINATION: lazy_gettext('Single knockout'),
    EliminationMode.DOUBLE_ELIMINATION: lazy_gettext('Double knockout'),
    EliminationMode.ROUND_ROBIN: lazy_gettext('Everyone plays everyone'),
    EliminationMode.NONE: lazy_gettext('No knockout'),
}


def _describe_request_elimination_mode_reason(reason: str):
    """Turn an `allowed_elimination_modes` reason code into text."""
    if reason.startswith('only_'):
        game_format = GameFormat[reason.removeprefix('only_').upper()]
        return lazy_gettext('only %(format)s', format=game_format.label)
    if reason.startswith('invalid_for_'):
        game_format = GameFormat[reason.removeprefix('invalid_for_').upper()]
        return lazy_gettext('not with %(format)s', format=game_format.label)
    return reason


def _reasons_by_format(
    mode: EliminationMode,
    modes_by_format: dict[GameFormat, dict[EliminationMode, str | None]],
) -> dict[str, str | None]:
    """Map every `GameFormat` value to `mode`'s reason for that format.

    Mirrors the identically-named helper in `blueprints/site/forms.py`.
    ``None`` marks `mode` as valid for that format. Serialized to the
    `<option>`'s `data-reasons` JSON so `lan_tournament_request.js` can
    re-disable/re-enable options after a client-side game-format
    switch, with no server round trip and no hardcoded copy of its own.
    """
    result: dict[str, str | None] = {}
    for fmt, modes in modes_by_format.items():
        reason = modes[mode]
        result[fmt.value] = (
            str(_describe_request_elimination_mode_reason(reason))
            if reason is not None
            else None
        )
    return result


class TournamentRequestUpdateForm(LocalizedForm):
    """Edit an open tournament request. Admin surface.

    Same field set as the site's `TournamentProposeForm`
    (`blueprints/site/forms.py`). Compromise C2 is the one deliberate
    difference: `game_format`/`elimination_mode` render as
    `SelectField`s here rather than the site's `RadioField`s, per the
    admin design. Invalid elimination modes are rendered `disabled`,
    with the reason folded into the option label -- decision D10:
    never hidden.
    """

    name = StringField(lazy_gettext('Name'), [InputRequired(), Length(max=80)])
    game = StringField(lazy_gettext('Game'), [InputRequired(), Length(max=80)])
    game_format = SelectField(lazy_gettext('Game format'), [InputRequired()])
    elimination_mode = SelectField(
        lazy_gettext('Tournament mode'), [InputRequired()]
    )
    team_size = IntegerField(
        lazy_gettext('Team size'),
        [InputRequired(), SafeNumberRange(min=1, max=64)],
    )
    participant_limit = IntegerField(
        lazy_gettext('Participant limit'),
        [
            InputRequired(),
            SafeNumberRange(
                min=2,
                max=tournament_request_domain_service.MAX_PARTICIPANT_LIMIT,
            ),
        ],
    )
    preferred_start_time = DateTimeLocalField(
        lazy_gettext('Preferred start'),
        validators=[
            InputRequired(),
            tournament_request_domain_service.year_in_range_validator,
        ],
    )
    preferred_end_time = DateTimeLocalField(
        lazy_gettext('Preferred end'),
        validators=[
            InputRequired(),
            tournament_request_domain_service.year_in_range_validator,
        ],
    )
    description = TextAreaField(
        lazy_gettext('Short description'), [InputRequired(), Length(max=2000)]
    )
    special_rules = TextAreaField(
        lazy_gettext('Special rules'), [Optional(), Length(max=2000)]
    )
    notes = TextAreaField(
        lazy_gettext('Notes for the orga'), [Optional(), Length(max=2000)]
    )
    desired_template = StringField(
        lazy_gettext('Desired template'), [Optional(), Length(max=200)]
    )

    def set_format_choices(self) -> None:
        """Populate `game_format` and `elimination_mode` choices.

        Mirrors `TournamentProposeForm.set_format_choices`: every
        elimination mode is listed regardless of the selected game
        format, so a stale POST never trips a bare "invalid choice"
        error; only the *rendering* marks the currently-invalid modes
        disabled. Every `<option>` also carries a `data-reasons` JSON
        mapping (every `GameFormat` value to that mode's reason, or
        `None`) and a `data-label-base` (the plain label, no reason
        suffix), so `lan_tournament_request.js` can rewrite the
        disabled state and option text after a client-side game-format
        switch. `validate_request_fields`/`is_valid_combination`
        (called again in the view) is the real enforcement point.
        """
        self.game_format.choices = [
            (fmt.value, fmt.label) for fmt in GameFormat
        ]

        try:
            selected_format = GameFormat(self.game_format.data)
        except (ValueError, TypeError):
            selected_format = GameFormat.ONE_V_ONE

        modes_by_format = {
            fmt: dict(
                tournament_request_domain_service.allowed_elimination_modes(fmt)
            )
            for fmt in GameFormat
        }

        choices: list[tuple[str, str, dict[str, object]]] = []
        for mode, reason in modes_by_format[selected_format].items():
            label = _REQUEST_ELIMINATION_MODE_LABELS[mode]
            label_text = str(label)
            render_kw: dict[str, object] = {
                'data_label_base': label_text,
                'data_reasons': json.dumps(
                    _reasons_by_format(mode, modes_by_format)
                ),
            }
            if reason is None:
                choices.append((mode.value, label_text, render_kw))
            else:
                reason_text = _describe_request_elimination_mode_reason(reason)
                render_kw['disabled'] = True
                choices.append(
                    (
                        mode.value,
                        f'{label_text} ({reason_text})',
                        render_kw,
                    )
                )
        self.elimination_mode.choices = choices


class HighscoreSubmitForm(LocalizedForm):
    contestant = SelectField(lazy_gettext('Contestant'))
    score = IntegerField(
        lazy_gettext('Score'),
        validators=[InputRequired(), SafeNumberRange(min=0, max=999999999)],
    )
    note = StringField(
        lazy_gettext('Note'), [Length(max=200), storable_text]
    )
