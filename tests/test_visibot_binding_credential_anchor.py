"""A saved WeChat binding follows the original credential's live revocation state."""
import pytest
from english_class.dictionary import Dictionary
from english_class.store import Store,token_hash


def test_binding_digest_rechecks_role_student_and_revocation(tmp_path,dictionary_path):
    store=Store(tmp_path/'public.sqlite3',Dictionary(dictionary_path))
    parent='fixture-parent-for-binding';brain='fixture-brain-for-binding'
    store.add_student('s001',parent,brain)
    digest=token_hash(parent)
    assert store.authenticate_digest(digest)==store.authenticate(parent)=={'student_id':'s001','role':'parent'}
    assert store.authenticate_digest(token_hash(brain))=={'student_id':'s001','role':'brain'}
    with store.connect() as con:con.execute('DELETE FROM credentials WHERE hash=?',(digest,))
    assert store.authenticate_digest(digest) is None
    assert store.authenticate(parent) is None


@pytest.mark.parametrize('digest',[None,'','x'*64,'0'*63,'0'*65,42])
def test_invalid_credential_digest_is_not_an_identity(tmp_path,dictionary_path,digest):
    store=Store(tmp_path/'public.sqlite3',Dictionary(dictionary_path))
    assert store.authenticate_digest(digest) is None
