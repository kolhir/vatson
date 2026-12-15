from watson.speakable import SentenceChunker, to_speakable


def test_strips_inline_markdown():
    assert to_speakable("**Всё готово**, см. `app/main.py`") == "Всё готово, см. app/main.py"


def test_code_block_replaced_by_pointer():
    text = "Вот правка:\n```python\ndef secret_function():\n    return 1\n```\nПроверь."
    spoken = to_speakable(text)
    assert "код в терминале" in spoken.lower()
    assert "secret_function" not in spoken
    assert "return" not in spoken
    assert "Проверь." in spoken


def test_headings_and_list_markers_removed():
    spoken = to_speakable("# Итог\n- первое\n* второе\n")
    assert "#" not in spoken and "-" not in spoken and "*" not in spoken
    assert "Итог" in spoken and "первое" in spoken and "второе" in spoken


def test_urls_become_a_word():
    spoken = to_speakable("Смотри https://example.com/a/b?c=1 и [доку](https://docs.example.com/x).")
    assert "http" not in spoken and "example" not in spoken
    assert "ссылка" in spoken
    assert "доку" in spoken


def test_sentences_emitted_as_deltas_arrive():
    ch = SentenceChunker(600)
    assert ch.feed("Тесты про") == []
    assert ch.feed("шли. Две оши") == ["Тесты прошли."]
    assert ch.feed("бки.") == ["Две ошибки."]
    assert ch.flush() == []
    assert ch.truncated is False


def test_flush_returns_unterminated_tail():
    ch = SentenceChunker(600)
    assert ch.feed("Готово, запушить") == []
    assert ch.flush() == ["Готово, запушить"]


def test_abbreviation_and_decimal_do_not_split():
    ch = SentenceChunker(600)
    out = ch.feed("Это т.е. пример. Число 3.14 верное. ") + ch.flush()
    assert out == ["Это т.е. пример.", "Число 3.14 верное."]


def test_decimal_split_across_deltas():
    ch = SentenceChunker(600)
    out = ch.feed("Версия 3.") + ch.feed("14 вышла.") + ch.flush()
    assert out == ["Версия 3.14 вышла."]


def test_streamed_code_block_is_not_read_aloud():
    ch = SentenceChunker(600)
    out = []
    for delta in ["Вот код.\n``", "`py\nx = compute_secret()\n", "y = 2\n```\nГото", "во."]:
        out += ch.feed(delta)
    out += ch.flush()
    joined = " ".join(out)
    assert "compute_secret" not in joined and "y = 2" not in joined
    assert out[0] == "Вот код."
    assert "код в терминале" in joined.lower()
    assert out[-1] == "Готово."


def test_long_answer_is_cut_at_limit():
    ch = SentenceChunker(600)
    out = []
    for i in range(40):
        out += ch.feed(f"Это предложение номер {i} из длинного ответа. ")
    spoken = " ".join(out)
    assert 0 < len(spoken) <= 600
    assert ch.truncated is True
    assert ch.feed("Ещё одно предложение. ") == []
    assert ch.flush() == ["Остальное в терминале."]
