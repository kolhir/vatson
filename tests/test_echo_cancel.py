import asyncio

from watson.audio_io import EchoCancel


class FakePactl:
    def __init__(self, modules: str = "", fail_load: bool = False) -> None:
        self.calls: list[list[str]] = []
        self._modules, self._fail_load = modules, fail_load

    async def __call__(self, *args: str) -> str:
        self.calls.append(list(args))
        if args[0] == "get-default-source":
            return "alsa_input.mic\n"
        if args[0] == "get-default-sink":
            return "alsa_output.speakers\n"
        if args[:3] == ("list", "short", "modules"):
            return self._modules
        if args[0] == "load-module":
            if self._fail_load:
                raise RuntimeError("no such module")
            return "77\n"
        return ""


def enter(pactl, source=None, sink=None):
    async def go():
        async with EchoCancel(source, sink, run=pactl) as devices:
            return devices
    return asyncio.run(go())


def test_loads_the_canceller_on_the_default_devices_and_hands_out_its_own():
    pactl = FakePactl()
    assert enter(pactl) == ("watson_mic", "watson_out")
    load = next(c for c in pactl.calls if c[0] == "load-module")
    assert load[1] == "module-echo-cancel"
    assert {"aec_method=webrtc", "source_name=watson_mic", "sink_name=watson_out",
            "source_master=alsa_input.mic", "sink_master=alsa_output.speakers"} <= set(load)


def test_configured_devices_become_the_masters():
    pactl = FakePactl()
    enter(pactl, "usb_mic", "usb_out")
    load = next(c for c in pactl.calls if c[0] == "load-module")
    assert "source_master=usb_mic" in load and "sink_master=usb_out" in load


def test_other_programs_keep_their_default_devices():
    pactl = FakePactl()
    enter(pactl)
    after_load = pactl.calls[[c[0] for c in pactl.calls].index("load-module") + 1:]
    assert ["set-default-source", "alsa_input.mic"] in after_load
    assert ["set-default-sink", "alsa_output.speakers"] in after_load


def test_unloads_its_module_on_exit():
    pactl = FakePactl()
    enter(pactl)
    assert pactl.calls[-1] == ["unload-module", "77"]


def test_removes_a_leftover_from_a_crashed_run_first():
    pactl = FakePactl(modules="12\tmodule-foo\t\n40\tmodule-echo-cancel\taec_method=webrtc source_name=watson_mic\n")
    enter(pactl)
    names = [c[0] for c in pactl.calls]
    assert ["unload-module", "40"] in pactl.calls
    assert pactl.calls.index(["unload-module", "40"]) < names.index("load-module")
    assert ["unload-module", "12"] not in pactl.calls


def test_without_the_module_falls_back_to_the_plain_devices():
    pactl = FakePactl(fail_load=True)
    assert enter(pactl, "usb_mic", None) == ("usb_mic", None)
    assert not any(c[0] == "unload-module" for c in pactl.calls)


def test_a_microphone_that_clips_in_silence_is_overloaded():
    import numpy as np
    from watson.audio_io import mic_overloaded

    rng = np.random.default_rng(0)
    assert mic_overloaded([rng.normal(0, 1.0, 1280).astype(np.float32) for _ in range(6)])
    assert not mic_overloaded([rng.normal(0, 0.02, 1280).astype(np.float32) for _ in range(6)])
    loud_word = [np.full(1280, 0.01, np.float32)] * 5 + [np.full(1280, 1.2, np.float32)]
    assert not mic_overloaded(loud_word)  # one loud frame is somebody talking, not a broken gain
