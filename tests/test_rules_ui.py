"""Stable, accessible contract for the conversation-specific rules composer."""
from html.parser import HTMLParser
from pathlib import Path


STATIC = Path(__file__).resolve().parents[1] / 'game_desktop' / 'static'


class Elements(HTMLParser):
    def __init__(self):
        super().__init__()
        self.by_id = {}

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if 'id' in attrs:
            self.by_id[attrs['id']] = (tag, attrs)


def test_rules_form_has_explicit_scope_and_accessible_feedback():
    html = (STATIC / 'index.html').read_text(encoding='utf-8')
    elements = Elements()
    elements.feed(html)
    ids = elements.by_id
    assert ids['rules-form'][0] == 'form'
    assert ids['rules-content'][0] == 'textarea'
    assert ids['rules-content'][1]['maxlength'] == '20000'
    assert 'required' in ids['rules-content'][1]
    assert ids['rules-save'][1]['type'] == 'submit'
    assert ids['rules-error'][1]['role'] == 'alert'
    assert ids['rules-status'][1]['role'] == 'status'
    assert ids['memory-scope-notice'][1]['role'] == 'status'
    assert '本游戏规则' in html and '仅用于当前对话的游戏' in html
    assert '后续会话可继续使用' not in html


def test_rules_use_persisted_conversation_memories_only():
    script = (STATIC / 'app.js').read_text(encoding='utf-8')
    assert '/api/games/' not in script
    assert 'session.rules_text' not in script
    assert '/api/sessions/${encodeURIComponent(sessionId)}/memory' in script
