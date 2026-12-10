from ansysem_agent_bridge import Installation, __version__


def test_package_version_and_installation_model() -> None:
    assert __version__ == "0.6.0a4"
    inst = Installation(
        instance_id="aedt-2026-1-00000000",
        root="/opt/ansys/v261/aedt",
        version="2026.1",
        executable="/opt/ansys/v261/aedt/ansysedt",
        source="config",
    )
    assert inst.to_dict()["version"] == "2026.1"
    assert inst.to_dict()["docs_root"] is None
