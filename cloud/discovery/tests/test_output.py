"""Main/sub choice, the cameras.yaml format, the comparison with M3, secrets and the command line."""
import importlib.util
import json
from functools import partial
from pathlib import Path

import pytest
import yaml

from fake_camera import PASSWORD, PASSWORD_IN_FILE, STREAMS, USER
from onvif_discovery import __main__ as cli
from onvif_discovery import inventory, output
from onvif_discovery.compare import compare
from onvif_discovery.credentials import Secrets, SecretsError
from onvif_discovery.streams import choose

A, B = "127.0.0.11", "127.0.0.12"
RECORDER = Path(__file__).resolve().parents[3] / "recorder"


def profile(token, w, h, codec="H264", path=None, kbps=500, source="v0"):
    return {"token": token, "width": w, "height": h, "codec": codec, "path": f"/{token}" if path is None else path,
            "kbps": kbps, "source": source}


def tokens(*profiles):
    main, sub, _ = choose(list(profiles))
    return main and main["token"], sub and sub["token"]


def test_choice_of_main_and_substream():
    big, mid, small, tiny = profile("a", 2560, 1440), profile("b", 1280, 720), profile("c", 640, 360), profile("d", 176, 144)
    assert tokens(small, big) == ("a", "c")                                # not by order
    assert tokens(big, mid, small, tiny) == ("a", "c")                     # closest to 640x360
    assert tokens(big, profile("j", 640, 360, "JPEG"), mid) == ("a", "b")   # the recorder cannot use JPEG
    assert tokens(big, profile("e", 2560, 1440)) == ("a", None)
    assert tokens(big, profile("x", 640, 360, path="")) == ("a", None)
    assert tokens(big, profile("o", 640, 360, source="v1")) == ("a", None)  # another lens is not the substream
    assert tokens() == (None, None)


def recorder_loader():
    path = RECORDER / "tools" / "gen_config.py"
    if not path.exists():
        pytest.skip("the recorder folder is not in this checkout")
    spec = importlib.util.spec_from_file_location("gen_config", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_recorders_own_tool_accepts_the_entries(lab, tmp_path):
    lab.camera(A)
    lab.camera(B, audio="")
    lab.scan(hosts=[A, B], credentials="TESTCAM")
    text = output.yaml_entries(lab.result)
    (tmp_path / "cameras.yaml").write_text(text, encoding="utf-8")
    gen = recorder_loader()
    inv = gen.load_inventory(tmp_path / "cameras.yaml")
    assert gen.build_go2rtc(inv)["streams"]["cam01_main"] == [
        "rtsp://${TESTCAM_USER}:${TESTCAM_PASSWORD}@127.0.0.11:554/media/live/1/1"]
    assert set(gen.build_frigate(inv)["cameras"]) == {"cam01", "cam02"}
    first = {k: v for k, v in inv["cameras"][0].items()}
    assert first == {"id": "cam01", "name": "VIVO-CAM-01", "host": A, "port": 554, "main_path": "/media/live/1/1",
                     "sub_path": "/media/live/1/2", "hwaccel": "preset-intel-qsv-h264", "credentials": "TESTCAM",
                     "audio": "aac", "model": "A_ONVIF_CAMERA N501", "firmware": "V1.0.4.12-build:20260203164758", "notes": ""}
    assert inv["cameras"][1]["audio"] == "none"
    assert "# H265 Main 2560x1440 15 fps 2048 kbps GOP 60 (ONVIF profile 0001)" in text


def test_the_field_names_and_order_are_those_of_the_real_camera_list(lab):
    real = inventory.load(RECORDER / "cameras.yaml")["cameras"][0]
    lab.camera(A)
    entry = lab.scan(A)[A]["entry"]
    assert list(entry) == [k for k in real]


def test_a_substream_with_the_sites_codec_needs_no_decoder_line(lab):
    lab.camera(A, streams=[STREAMS[0], {**STREAMS[1], "codec": "H265"}])
    assert "hwaccel" not in lab.scan(A)[A]["entry"]


@pytest.mark.parametrize("audio, expected", [("G711", "aac"), ("AAC", "copy"), ("MP4A-LATM", "copy"), ("", "none")])
def test_audio(lab, audio, expected):
    lab.camera(A, audio=audio)
    assert lab.scan(A)[A]["entry"]["audio"] == expected


def test_camera_text_cannot_change_the_yaml_or_the_table(lab):
    evil = 'x"\n  - id: evil # | y'
    lab.camera(A, model=evil, serial="1\n    host: 6.6.6.6")
    lab.scan(A)
    cams = yaml.safe_load(output.yaml_entries(lab.result, include_known=True))["cameras"]
    assert len(cams) == 1 and cams[0]["host"] == A and cams[0]["model"].endswith('x" - id: evil # | y')
    assert "# \\| y" in output.table(lab.result)


def test_known_cameras_are_not_offered_again(lab):
    lab.camera(A)
    lab.scan(A)
    assert output.yaml_entries(lab.result) == "" and "cam01" in output.yaml_entries(lab.result, include_known=True)


def test_the_entries_file_says_why_it_has_no_entries(lab):
    lab.camera(A)
    lab.scan(A)
    text = output.why_no_entries(lab.result)
    assert yaml.safe_load(text) is None and all(line.startswith("#") for line in text.splitlines())
    assert "read completely: 1, all already in cameras.yaml" in text and "--all" in text and "could not" not in text
    lab.camera(B)                                       # a camera that is not in the list and gets no login
    lab.scan(A, subnet="127.0.0.8/29")
    assert "could not be read completely: 1. See results.md" in output.why_no_entries(lab.result)


def test_the_entries_warn_against_copying_the_cameras_line(lab):
    lab.camera(A)
    lab.scan(hosts=[A], credentials="TESTCAM")
    first, note, entry = output.yaml_entries(lab.result).splitlines()[:3]
    assert first == "cameras:" and entry == "  - id: cam01"
    assert note.startswith("# Copy only the entries below this line")


def configured(**changes):
    return {"site": {"hwaccel": "preset-intel-qsv-h265"}, "cameras": [{
        "id": "cam01", "name": "VIVO-CAM-01", "host": A, "port": 554, "main_path": "/media/live/1/1",
        "sub_path": "/media/live/1/2", "hwaccel": "preset-intel-qsv-h264", "credentials": "TESTCAM", "audio": "aac",
        "model": "A_ONVIF_CAMERA N501", "firmware": "V1.0.4.12-build:20260203164758", "notes": "", **changes}]}


def test_compare_passes_only_when_everything_matches(lab):
    lab.camera(A)
    lab.scan(A)
    assert compare(lab.result, configured())[1]
    report, good = compare(lab.result, configured(sub_path="/other", firmware="old"))
    assert not good and "sub_path" in report and "firmware" in report and "main_path:" not in report


def test_compare_fails_for_missing_cameras_and_an_empty_list(lab):
    lab.scan(A)
    report, good = compare(lab.result, configured())
    assert not good and "not discovered" in report
    assert not compare({"cameras": []}, configured())[1]
    assert not compare({"cameras": []}, {"site": {}, "cameras": []})[1]


def test_secrets_file_format_and_hiding(tmp_path):
    f = tmp_path / "secrets.env"
    f.write_text(f"# comment\n\nA_USER={USER}\nA_PASSWORD={PASSWORD_IN_FILE}\nB_USER='bob'\nB_PASSWORD=\"quoted1\"\n")
    s = Secrets.load(f)
    assert s.login("A") == (USER, PASSWORD) and s.login("B") == ("bob", "quoted1") and s.login("C") is None
    shown = json.dumps(s.redact({"a": [f"x {PASSWORD} y", f"rtsp://u:{PASSWORD_IN_FILE}@h/p"], "n": 5}))
    assert PASSWORD not in shown and PASSWORD_IN_FILE not in shown and '"n": 5' in shown
    assert "hunter" not in s.redact("/user=a&password=hunter22&channel=1")
    assert "quoted1" not in repr(s)
    with pytest.raises(SecretsError, match="does not exist"):
        Secrets.load(tmp_path / "none")


@pytest.fixture
def site(tmp_path):
    (tmp_path / "secrets.env").write_text(f"TESTCAM_USER={USER}\nTESTCAM_PASSWORD={PASSWORD_IN_FILE}\n")
    (tmp_path / "cameras.yaml").write_text(yaml.safe_dump(configured()))
    return tmp_path


def run(lab, site, *more):
    return cli.main(["scan", "--cameras", str(site / "cameras.yaml"), "--secrets", str(site / "secrets.env"),
                     "--no-multicast", "--port", str(lab.port), "--out", str(site / "out"), "--timeout", "2", *more])


def test_command_line_scan_then_compare(lab, site, capsys, monkeypatch):
    monkeypatch.setattr(cli, "Options", partial(cli.Options, discovery_seconds=0.2))
    lab.camera(A, answers_discovery=False, serial=PASSWORD.replace("&", "&amp;"))      # a camera that repeats the password
    before = (site / "cameras.yaml").read_bytes()
    entries = site / "out" / "cameras.discovered.yaml"
    assert run(lab, site, "--all") == 0
    assert yaml.safe_load(entries.read_text(encoding="utf-8"))["cameras"][0]["id"] == "cam01"
    assert run(lab, site) == 0                                                        # every camera is in the list
    assert entries.read_text(encoding="utf-8").startswith("# No new camera")
    assert cli.main(["compare", str(site / "out" / "results.json"), "--cameras", str(site / "cameras.yaml")]) == 0
    written = "".join(f.read_text(encoding="utf-8") for f in (site / "out").iterdir())
    shown = capsys.readouterr()
    for secret in (PASSWORD, PASSWORD_IN_FILE):
        assert secret not in shown.out + shown.err + written
    assert "1 of 1 cameras match" in shown.out
    assert (site / "cameras.yaml").read_bytes() == before


def test_command_line_exit_codes(lab, site, capsys, monkeypatch):
    monkeypatch.setattr(cli, "Options", partial(cli.Options, discovery_seconds=0.2))
    assert run(lab, site) == 1                                                        # the camera is not there
    lab.camera(A, answers_discovery=False)
    (site / "secrets.env").unlink()
    assert run(lab, site) == 2 and "does not exist" in capsys.readouterr().err
    assert run(lab, site, "--no-login") == 0                                          # needs no secrets file
    (site / "bad.json").write_text("[]")
    assert cli.main(["compare", str(site / "bad.json"), "--cameras", str(site / "cameras.yaml")]) == 2


def test_command_line_hints_at_subnet_when_unlisted_cameras_were_not_asked(lab, site, capsys, monkeypatch):
    monkeypatch.setattr(cli, "Options", partial(cli.Options, discovery_seconds=0.4, discovery_port=lab.udp,
                                                rtsp_port=lab.rtsp))
    lab.camera(A)
    lab.camera(B)                                                                     # not in cameras.yaml
    hint = "only listed cameras were asked directly; use --subnet to find others"
    assert run(lab, site, "--no-login") == 0
    shown = capsys.readouterr()
    assert hint in shown.err and B not in shown.out
    assert run(lab, site, "--no-login", "--subnet", "127.0.0.8/29") == 0
    shown = capsys.readouterr()
    assert hint not in shown.err and B in shown.out


@pytest.mark.parametrize("args", [["--subnet", "10.0.0.0/8"], ["--subnet", "8.8.8.0/24"], ["--hosts", "nonsense"],
                                  ["--credentials", "my password"]])
def test_command_line_refuses_bad_values(args):
    with pytest.raises(SystemExit):
        cli.main(["scan", *args])
