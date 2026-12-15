import threading
import time

import numpy as np
import pytest

from watson.models import Models, ModelsError, Server, ensure


class FakeWhisper:
    def segments(self, audio, prompt):
        return [(f"{len(audio)} отсчётов, подсказка: {prompt}", 0.1, -0.2)]


class FakeSilero:
    speakers = ["aidar", "baya"]

    def speak(self, text, voice, rate, pitch):
        if not text.strip("+ "):
            return np.zeros(0, dtype=np.float32)
        return np.full(len(text), 0.5 if voice == "aidar" else 0.25, dtype=np.float32)


SPEC = {"stt": "large-v3-turbo", "tts": "v5_6_ru", "accentor": True}


def start(path, spec=SPEC, linger_s=60.0):
    server = Server(path, FakeWhisper(), FakeSilero(), spec, linger_s)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    return server, thread


@pytest.fixture
def sock(tmp_path):
    return tmp_path / "m.sock"


def test_sound_goes_to_the_models_and_text_and_sound_come_back(sock):
    server, _ = start(sock)
    m = Models(sock)
    try:
        assert m.hello()["spec"] == SPEC and m.speakers == ["aidar", "baya"]
        assert m.segments(np.zeros(16000, dtype=np.float32), "Ватсон") == [("16000 отсчётов, подсказка: Ватсон", 0.1, -0.2)]
        said = m.speak("прив+ет", "aidar", "110%", "low")
        assert said.dtype == np.float32 and len(said) == 7 and float(said[0]) == 0.5
        assert len(m.speak("+", "aidar", "110%", "low")) == 0  # nothing pronounceable is not an error
    finally:
        m.close()
        server.stop()


def test_a_failure_inside_a_model_is_told_and_the_next_request_still_works(sock):
    server, _ = start(sock)
    server._whisper.segments = lambda audio, prompt: 1 / 0
    m = Models(sock)
    try:
        with pytest.raises(ModelsError, match="division"):
            m.segments(np.zeros(4, dtype=np.float32), "")
        assert len(m.speak("да", "baya", "100%", "low")) == 2
    finally:
        m.close()
        server.stop()


def test_the_models_stay_for_the_next_run_and_leave_when_nobody_came(sock):
    server, thread = start(sock, linger_s=0.4)
    first = Models(sock)
    first.hello()
    first.close()  # the assistant restarts itself…
    time.sleep(0.15)
    second = Models(sock)  # …and finds the models where they were
    assert second.hello()["pid"] == first_pid(server)
    time.sleep(0.7)
    assert thread.is_alive()  # someone is connected: they stay however long
    second.close()
    thread.join(timeout=3)
    assert not thread.is_alive() and not sock.exists()


def first_pid(server):
    import os
    return os.getpid()


def test_the_assistant_starts_the_models_when_they_are_not_there_and_replaces_ones_that_do_not_fit(sock):
    started, said = [], []

    def spawn(path, spec, linger_s):
        started.append(dict(spec))
        return start(path, spec)[0]

    a = ensure(SPEC, lambda kind, text: said.append(text), path=sock, spawn=spawn, wait_s=5)
    assert started == [SPEC] and a.hello()["spec"] == SPEC
    a.close()
    b = ensure(SPEC, lambda kind, text: said.append(text), path=sock, spawn=spawn, wait_s=5)
    assert len(started) == 1  # already there: nothing is loaded again
    b.close()
    other = {**SPEC, "tts": "v4_ru"}
    c = ensure(other, lambda kind, text: said.append(text), path=sock, spawn=spawn, wait_s=5)
    assert started == [SPEC, other] and c.hello()["spec"] == other  # another model was asked for
    c.quit()


def test_models_that_died_are_started_again_in_the_middle_of_work(sock):
    servers, said = [], []

    def spawn(path, spec, linger_s):
        servers.append(start(path, spec)[0])
        return servers[-1]

    m = ensure(SPEC, lambda kind, text: said.append((kind, text)), path=sock, spawn=spawn, wait_s=5)
    assert len(m.speak("да", "aidar", "100%", "low")) == 2
    servers[0].stop()
    time.sleep(0.9)  # a process that died drops its connections at once; this stand-in needs a moment to
    assert len(m.speak("снова", "aidar", "100%", "low")) == 5 and len(servers) == 2
    assert any(kind == "error" for kind, _ in said)
    m.quit()


def test_models_that_cannot_start_say_why(sock, tmp_path):
    class Dead:
        def poll(self):
            return 1

    with pytest.raises(ModelsError, match="не запустилась"):
        ensure(SPEC, lambda kind, text: None, path=sock, spawn=lambda path, spec, linger_s: Dead(), wait_s=2)
