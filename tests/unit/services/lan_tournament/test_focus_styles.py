"""
tests.unit.services.lan_tournament.test_focus_styles
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from pathlib import Path
import re


ROOT = Path(__file__).parents[4] / 'byceps'
STYLE = ROOT / 'static' / 'style'
TEMPLATES = ROOT / 'services' / 'lan_tournament' / 'blueprints'
SHEETS = sorted(STYLE.glob('lan_tournament*.css'))

FOCUS = re.compile(r':focus(?:-visible|-within)?(?![-\w])')
OUTLINE = re.compile(r'(?<![-\w])outline(?:-style|-width)?\s*:\s*([^;]+)')


def _rules(name):
    """Return (media, selector, outline) for each selector, in order."""
    css = (STYLE / name).read_text(encoding='utf-8')
    css = re.sub(r'/\*.*?\*/', '', css, flags=re.DOTALL)
    rules, stack, buffer = [], [], ''
    for token in re.split(r'([{}])', css):
        if token == '{':
            stack.append(buffer.rsplit(';', 1)[-1].strip())
            buffer = ''
        elif token == '}':
            prelude = stack.pop()
            if not prelude.startswith('@'):
                media = ' '.join(s for s in stack if s.startswith('@'))
                found = OUTLINE.findall(buffer)
                outline = found[-1].strip() if found else None
                # Split at commas outside of parentheses.
                for part in re.split(r',(?![^()]*\))', prelude):
                    rules.append((media, ' '.join(part.split()), outline))
            buffer = ''
        else:
            buffer += token
    return rules


def _removes(outline):
    return (
        re.match(r'(none|unset|initial|0(px)?)(?![\w.])', outline) is not None
        or 'transparent' in outline
    )


def _repairs(repair, removed):
    if not FOCUS.search(repair):
        return False
    element = FOCUS.sub('', removed)
    target = FOCUS.sub('', repair)
    # A field may show the focus of the control inside it.
    return element == target or (
        ':focus-within' in repair and element.startswith(target + ' ')
    )


def test_removed_outline_has_a_replacement():
    removed, unrepaired = 0, []
    for sheet in SHEETS:
        rules = _rules(sheet.name)
        for index, (_, selector, outline) in enumerate(rules):
            if outline is None or not _removes(outline):
                continue
            removed += 1
            if not any(
                later is not None
                and not _removes(later)
                and (not media or 'forced-colors: active' in media)
                and _repairs(other, selector)
                for media, other, later in rules[index + 1 :]
            ):
                unrepaired.append(f'{sheet.name}: {selector}')

    assert removed
    assert unrepaired == []


def test_forced_colors_blocks_only_style_focus():
    outlined = [
        (sheet.name, selector)
        for sheet in SHEETS
        for media, selector, outline in _rules(sheet.name)
        if 'forced-colors: active' in media and outline is not None
    ]

    assert outlined
    assert [o for o in outlined if not FOCUS.search(o[1])] == []


def test_both_layouts_load_the_summary_rule():
    for surface in ('admin', 'site'):
        layout = (
            TEMPLATES / surface / 'templates' / 'layout' / surface
        ) / 'lan_tournament.html'
        assert 'style/lan_tournament_rulings.css' in layout.read_text(
            encoding='utf-8'
        )

    assert any(
        not media
        and selector == 'summary:focus-visible'
        and outline is not None
        and not _removes(outline)
        for media, selector, outline in _rules('lan_tournament_rulings.css')
    )
