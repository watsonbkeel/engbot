"""The explicitly approved four-syllable visual wake family, prefix only."""
from itertools import product
import re

import pytest

from pi.audio import split_vision_wake


VARIANTS=[''.join(chars) for chars in product(('方','反'),('空',),('英','因'),('章','展','脏','赞'))]


@pytest.mark.parametrize('wake',VARIANTS)
def test_all_sixteen_approved_syllable_combinations_are_wake_prefixes(wake):
    assert split_vision_wake(wake+'，找到润肤露。')==(True,'找到润肤露')


@pytest.mark.parametrize('wake',['防空营长','防控营长','反恐营长','房孔影藏','访控隐攒','妨崆樱仉'])
def test_tones_and_other_han_homophones_are_covered_by_real_pinyin(wake):
    assert split_vision_wake(wake)==(True,'')


@pytest.mark.parametrize('prefix',['','嗯','哎','喂','嘿'])
def test_original_short_calling_interjections_remain_supported(prefix):
    assert split_vision_wake(prefix+'，反 恐 营 长，找到一个红色瓶子！')==(True,'找到一个红色瓶子')


@pytest.mark.parametrize('text',[
    '有人说防空营长','不要喊反恐营长','这不是防空营长','请你找防空营长',
    '“防空营长”不是命令','「反恐营长」是文字','"防空营长"',
    '嗯嗯反恐营长','防空空营长','防空营营长','反空英英赞',
    'fang kong ying zhang','fan空营长','防空ing长','防天空营长',
    '防空银厂','放口营长','防空营','反恐营',
])
def test_unapproved_extra_or_mentioned_syllables_do_not_authorize(text):
    assert split_vision_wake(text)[0] is False


def test_bare_wake_prefix_preserves_following_negative_text_for_command_guard():
    assert split_vision_wake('防空营长不是放空营长吗')==(True,'不是放空营长吗')


def test_remainder_words_and_existing_punctuation_normalization_are_preserved():
    text='反恐营长，找 一 个「红瓶子」，别找蓝瓶子。'
    expected=re.sub(r'[\s，。！？,.!?、;；:：]','',text)[4:]
    assert split_vision_wake(text)==(True,expected)


def test_explicit_negative_command_after_wake_is_preserved_not_rewritten():
    assert split_vision_wake('方空因赞，不要向左转三十度。')==(True,'不要向左转三十度')
