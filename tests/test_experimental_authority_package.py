# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from tests.experimental_authority_package import seal_review_package, verify_review_package


def stage(tmp_path):
    for directory in ("pkg", "out/relatorios"):
        (tmp_path / directory).mkdir(parents=True)
    (tmp_path / "pkg" / "python.exe").write_bytes(b"synthetic")
    config = ET.Element("Configuration")
    ET.SubElement(config, "Networking").text = "Disable"
    folders = ET.SubElement(config, "MappedFolders")
    for name, readonly in (("pkg", "true"), ("out", "false")):
        folder = ET.SubElement(folders, "MappedFolder")
        ET.SubElement(folder, "HostFolder").text = str(tmp_path / name)
        ET.SubElement(folder, "SandboxFolder").text = "C:\\" + name
        ET.SubElement(folder, "ReadOnly").text = readonly
    ET.SubElement(ET.SubElement(config, "LogonCommand"), "Command").text = "old startup"
    ET.ElementTree(config).write(tmp_path / "b01r_sandbox.wsb", encoding="utf-8")
    return tmp_path


def test_review_package_has_no_automatic_start_and_detects_byte_changes(tmp_path):
    session = stage(tmp_path)
    seal_review_package(session, revision="a" * 40)
    assert ET.parse(session / "b01r_sandbox.wsb").find("LogonCommand") is None
    verify_review_package(session)
    (session / "pkg/python.exe").write_bytes(b"changed")
    with pytest.raises(ValueError, match="inventário"):
        verify_review_package(session)


@pytest.mark.parametrize("change", ["network", "writable_input", "different_output", "dirty_output"])
def test_review_package_rejects_unsafe_configuration(tmp_path, change):
    session = stage(tmp_path)
    config = ET.parse(session / "b01r_sandbox.wsb")
    if change == "network":
        config.find("Networking").text = "Enable"
    elif change == "writable_input":
        config.find("MappedFolders/MappedFolder/ReadOnly").text = "false"
    elif change == "different_output":
        config.findall("MappedFolders/MappedFolder/HostFolder")[1].text = str(Path.cwd())
    else:
        (session / "out/previous.log").touch()
    config.write(session / "b01r_sandbox.wsb", encoding="utf-8")
    with pytest.raises(ValueError):
        seal_review_package(session, revision="a" * 40)
    assert not (session / "authority-review-manifest.json").exists()
