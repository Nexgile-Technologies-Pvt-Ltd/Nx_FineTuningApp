"""The list of licences on "About". Every part named "sample" is made up."""

from __future__ import annotations

import json
import platform
from collections.abc import Iterator
from importlib.metadata import distributions
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nx_engine.modules.security import licences
from nx_engine.modules.security.licences import LicencesMissingError, Notice, Notices
from nx_engine.modules.security.supply import collect, parts
from nx_engine.modules.security.supply.__main__ import main
from nx_engine.modules.security.supply.collect import APP, CollectError
from nx_engine.modules.security.supply.parts import Product

ENGINE = Path("nx_engine/modules/security")


@pytest.fixture(autouse=True)
def fresh() -> Iterator[None]:
    licences.notices.cache_clear()
    yield
    licences.notices.cache_clear()


def packages(tmp_path: Path) -> Path:
    """The `site-packages` of an engine folder, with one package from outside."""
    folder = tmp_path / "python" / "lib" / "python3.12" / "site-packages"
    (folder / ENGINE).mkdir(parents=True)
    (folder.parent / "LICENSE.txt").write_text("Sample licence of Python", "utf-8")
    info = folder / "sample_part-1.2.dist-info"
    (info / "licenses" / "vendored").mkdir(parents=True)
    (info / "METADATA").write_text(
        "Metadata-Version: 2.4\nName: sample_part\nVersion: 1.2\nLicense-Expression: MIT\n", "utf-8"
    )
    (info / "licenses" / "LICENSE").write_text("Sample text\r\nof the part\n", "utf-8")
    (info / "licenses" / "vendored" / "terms.txt").write_text("Sample text inside it", "utf-8")
    listed = ["METADATA", "licenses/LICENSE", "licenses/vendored/terms.txt", "RECORD"]
    (info / "RECORD").write_text("".join(f"{info.name}/{it},,\n" for it in listed), "utf-8")
    ours = folder / "nx_engine-0.1.0.dist-info"
    ours.mkdir()
    (ours / "METADATA").write_text(
        "Metadata-Version: 2.4\nName: nx-engine\nVersion: 0.1.0\n", "utf-8"
    )
    return folder


def in_app(found: Notices) -> dict[str, tuple[int, Notice]]:
    return {part.name: (n, part) for n, part in enumerate(found.parts) if part.found_in == APP}


def test_this_checkout_lists_every_part_that_ships() -> None:
    found = licences.notices()
    names = {part.name.lower().replace("_", "-").replace(".", "-") for part in found.parts}
    shipped = [
        part
        for part in parts.python_lock(
            parts.ROOT, Path("uv.lock"), {"nx-engine": Product.APP, "nx-gateway": Product.APP}
        )
        if part.ships_in
    ]
    assert len(shipped) > 30
    # Those for another system are not installed here. A build lists what is in its own folder.
    installed = {part.name for part in shipped} & {collect._name(it) for it in distributions()}
    assert installed <= names
    assert all(part.licence for part in found.parts if part.found_in == APP)


def test_sqlcipher_brings_the_notice_of_its_makers() -> None:
    """Its licence asks for this text in every copy that is passed on."""
    found = licences.notices()
    number, part = in_app(found)["SQLCipher, in sqlcipher3"]
    assert part.licence == "BSD-3-Clause"
    text = found.text_of(number)
    assert "ZETETIC LLC" in text
    assert "Redistributions in binary form must reproduce the above copyright" in text
    assert "EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE." in text


def test_each_library_inside_another_part_has_a_text() -> None:
    found = in_app(licences.notices())
    built_in = [part for name, (_, part) in found.items() if ", in " in name]
    assert len(built_in) == len(list((Path(collect.__file__).parent / "notices").glob("*.txt")))
    assert all(part.texts for part in built_in)


def test_the_parts_of_chromium_are_listed_one_by_one() -> None:
    page = """
    <div class="product">
    <span class="title">Sample &amp; Co</span>
    <span class="homepage"><a href="https://sample.example/">homepage</a></span>
    <div class="license">
    <pre>Use it &lt;freely&gt;.</pre>
    </div></div>
    <div class="product">
    <span class="title">Sample without a page</span>
    <div class="license">
    <pre>Other text</pre>
    </div></div>
    """
    one, two = collect.chromium(page, str)
    assert (one.name, one.url, one.texts) == (
        "Sample & Co",
        "https://sample.example/",
        ("Use it <freely>.",),
    )
    assert (two.name, two.url, two.texts) == ("Sample without a page", "", ("Other text",))


@pytest.mark.parametrize("page", ["", '<div class="product">in a new form</div>'])
def test_a_page_of_chromium_in_a_new_form_stops_the_build(page: str) -> None:
    with pytest.raises(CollectError, match="parts of Chromium"):
        collect.chromium(page, str)


def test_the_build_writes_what_the_installed_app_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not (parts.ROOT / collect.ELECTRON / "dist" / "LICENSES.chromium.html").is_file():
        pytest.skip("Electron is not downloaded on this computer")
    folder = packages(tmp_path)
    assert main(["licences", str(folder)]) == 0

    monkeypatch.setattr(licences, "FILE", folder / ENGINE / "licences.json.gz")
    monkeypatch.setattr(licences, "LOCKFILE", tmp_path / "not-there")
    found = licences.notices()
    number, part = in_app(found)["sample_part"]
    assert (part.version, part.licence) == ("1.2", "MIT")
    assert found.text_of(number) == "Sample text\nof the part\n\n\nSample text inside it"
    number, python = in_app(found)["Python"]
    assert found.text_of(number) == "Sample licence of Python"
    assert python.version == next(parts.bundled_python(parts.ROOT)).version.removeprefix("v")
    assert {"react", "Electron"} <= in_app(found).keys()
    assert not {"nx-engine", "fastapi"} & in_app(found).keys(), "only what is in the folder"


def test_the_list_of_a_team_server_has_no_parts_of_the_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = packages(tmp_path)
    (folder.parent / "LICENSE.txt").unlink()  # it runs with the Python of its image
    assert main(["licences", str(folder), "--server"]) == 0

    monkeypatch.setattr(licences, "FILE", folder / ENGINE / "licences.json.gz")
    monkeypatch.setattr(licences, "LOCKFILE", tmp_path / "not-there")
    found = licences.notices()
    names = in_app(found).keys()
    assert {"Python", "sample_part", "SQLCipher, in sqlcipher3"} <= names
    assert not {"react", "Electron"} & names
    number, python = in_app(found)["Python"]
    assert python.version == platform.python_version()
    assert "PYTHON SOFTWARE FOUNDATION" in found.text_of(number)


def test_a_build_without_the_licence_of_python_stops(tmp_path: Path) -> None:
    folder = packages(tmp_path)
    (folder.parent / "LICENSE.txt").unlink()
    assert main(["licences", str(folder)]) == 1
    assert not (folder / ENGINE / "licences.json.gz").exists()


def test_a_folder_without_the_engine_is_refused(tmp_path: Path) -> None:
    assert main(["licences", str(tmp_path)]) == 1


def test_an_installed_app_without_the_list_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(licences, "FILE", tmp_path / "not-there")
    monkeypatch.setattr(licences, "LOCKFILE", tmp_path / "not-there")
    with pytest.raises(LicencesMissingError, match="has no list of the licences"):
        licences.notices()


def test_the_same_text_is_kept_once(tmp_path: Path) -> None:
    part = Notice(name="sample", found_in=APP, texts=("a",))
    found = Notices([part, part], {"a": "Sample text"})
    licences.write(found, tmp_path / "file")
    assert licences.read(tmp_path / "file") == found
    assert json.dumps(found.texts).count("Sample text") == 1


def test_the_routes_give_the_list_and_one_text(client: TestClient) -> None:
    listed = client.get("/api/v1/security/licences").json()
    part = next(it for it in listed if it["name"] == "SQLCipher, in sqlcipher3")
    assert (part["licence"], part["has_text"]) == ("BSD-3-Clause", True)
    text = client.get(f"/api/v1/security/licences/{part['number']}").json()["text"]
    assert "ZETETIC LLC" in text
    for number in (-1, len(listed)):
        assert client.get(f"/api/v1/security/licences/{number}").status_code == 404
