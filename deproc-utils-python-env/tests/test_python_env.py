import os
import tempfile
from unittest.mock import patch

from deproc.utils.python_env.detect import _is_venv, detect_venv, parse_pyvenv_cfg
from deproc.utils.python_env.discovery import (
    _parse_metadata,
    _parse_top_level,
    find_site_packages,
    list_installed_packages,
)


class TestDetectVenv:
    def test_detect_venv_no_venv(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {}, clear=True),
        ):
            result = detect_venv(tmp, {})
            assert result is None

    def test_detect_venv_from_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            venv_dir = os.path.join(tmp, ".venv")
            os.mkdir(venv_dir)
            open(os.path.join(venv_dir, "pyvenv.cfg"), "w").close()
            result = detect_venv(tmp, {"venv_path": venv_dir})
            assert result == os.path.abspath(venv_dir)

    def test_detect_venv_base_path_convention(self):
        with tempfile.TemporaryDirectory() as tmp:
            venv_dir = os.path.join(tmp, ".venv")
            os.mkdir(venv_dir)
            open(os.path.join(venv_dir, "pyvenv.cfg"), "w").close()
            with patch.dict(os.environ, {}, clear=True):
                result = detect_venv(tmp, {})
                assert result == os.path.abspath(venv_dir)

    def test_is_venv_with_cfg(self):
        with tempfile.TemporaryDirectory() as tmp:
            assert not _is_venv(tmp)
            open(os.path.join(tmp, "pyvenv.cfg"), "w").close()
            assert _is_venv(tmp)

    def test_parse_pyvenv_cfg(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "pyvenv.cfg")
            with open(cfg_path, "w") as f:
                f.write(
                    "home = /usr/bin\nversion = 3.12\ninclude-system-site-packages = false\n"
                )
            result = parse_pyvenv_cfg(tmp)
            assert result["home"] == "/usr/bin"
            assert result["version"] == "3.12"
            assert result["include-system-site-packages"] == "false"

    def test_parse_pyvenv_cfg_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = parse_pyvenv_cfg(tmp)
            assert result == {}


class TestDiscovery:
    def test_find_site_packages(self):
        with tempfile.TemporaryDirectory() as tmp:
            lib_python = os.path.join(tmp, "lib", "python3.12", "site-packages")
            os.makedirs(lib_python)
            result = find_site_packages(tmp)
            assert result == os.path.abspath(lib_python)

    def test_find_site_packages_not_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = find_site_packages(tmp)
            assert result is None

    def test_parse_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            meta_path = os.path.join(tmp, "METADATA")
            with open(meta_path, "w") as f:
                f.write("Name: requests\nVersion: 2.31.0\nSummary: HTTP library\n\n")
            result = _parse_metadata(meta_path)
            assert result["Name"] == "requests"
            assert result["Version"] == "2.31.0"

    def test_parse_metadata_missing(self):
        result = _parse_metadata("/nonexistent")
        assert result == {}

    def test_parse_top_level(self):
        with tempfile.TemporaryDirectory() as tmp:
            tl_path = os.path.join(tmp, "top_level.txt")
            with open(tl_path, "w") as f:
                f.write("requests\nrequests.models\n")
            result = _parse_top_level(tl_path)
            assert result == ["requests", "requests.models"]

    def test_parse_top_level_missing(self):
        result = _parse_top_level("/nonexistent")
        assert result == []

    def test_list_installed_packages(self):
        with tempfile.TemporaryDirectory() as tmp:
            dist_info = os.path.join(tmp, "requests-2.31.0.dist-info")
            os.mkdir(dist_info)
            with open(os.path.join(dist_info, "METADATA"), "w") as f:
                f.write("Name: requests\nVersion: 2.31.0\n\n")
            with open(os.path.join(dist_info, "top_level.txt"), "w") as f:
                f.write("requests\n")
            results = list_installed_packages(tmp)
            assert len(results) == 1
            assert results[0].name == "requests"
            assert results[0].version == "2.31.0"
            assert results[0].top_level_modules == ["requests"]
            assert results[0].editable_origin is None


def _write_dist_info(
    site_packages: str,
    dist_info_name: str,
    files: dict[str, str],
) -> None:
    dist_info = os.path.join(site_packages, dist_info_name)
    os.makedirs(dist_info)
    for name, content in files.items():
        with open(os.path.join(dist_info, name), "w") as f:
            f.write(content)


class TestTopLevelFromRecord:
    def test_infers_top_level_from_record_without_top_level_txt(self):
        record = "\n".join(
            [
                "acme/__init__.py,sha256=abc,10",
                "acme/core.py,sha256=abc,10",
                "acme/__pycache__/core.cpython-312.pyc,,",
                "acme\\windows.py,sha256=abc,10",
                "acme_ns/billing/__init__.py,sha256=abc,10",
                "acme_single.py,sha256=abc,10",
                "_acme_speedups.cpython-312-darwin.so,sha256=abc,10",
                "_acme_win.cp312-win_amd64.pyd,sha256=abc,10",
                "__pycache__/acme_single.cpython-312.pyc,,",
                "acme_hook.pth,sha256=abc,10",
                "acme_assets/logo.png,sha256=abc,10",
                "README.md,sha256=abc,10",
                "../../../bin/acme,sha256=abc,10",
                "/usr/local/bin/acme-tool,sha256=abc,10",
                "acme-1.0.dist-info/METADATA,sha256=abc,10",
                "acme-1.0.dist-info/licenses/LICENSE,sha256=abc,10",
                "acme-1.0.dist-info/RECORD,,",
                "",
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            _write_dist_info(
                tmp,
                "acme-1.0.dist-info",
                {"METADATA": "Name: acme\nVersion: 1.0\n\n", "RECORD": record},
            )
            results = list_installed_packages(tmp)
            assert len(results) == 1
            assert results[0].top_level_modules == [
                "_acme_speedups",
                "_acme_win",
                "acme",
                "acme_ns",
                "acme_single",
            ]

    def test_empty_top_level_txt_falls_back_to_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write_dist_info(
                tmp,
                "acme-1.0.dist-info",
                {
                    "METADATA": "Name: acme\nVersion: 1.0\n\n",
                    "RECORD": "acme/__init__.py,sha256=abc,10\n",
                    "top_level.txt": "\n",
                },
            )
            assert list_installed_packages(tmp)[0].top_level_modules == ["acme"]

    def test_top_level_txt_takes_precedence_over_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write_dist_info(
                tmp,
                "acme-1.0.dist-info",
                {
                    "METADATA": "Name: acme\nVersion: 1.0\n\n",
                    "RECORD": "acme/__init__.py,,\nacme_extra.py,,\n",
                    "top_level.txt": "acme\n",
                },
            )
            assert list_installed_packages(tmp)[0].top_level_modules == ["acme"]

    def test_editable_install_does_not_infer_from_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write_dist_info(
                tmp,
                "acme-1.0.dist-info",
                {
                    "METADATA": "Name: acme\nVersion: 1.0\n\n",
                    "RECORD": "_editable_impl_acme.pth,,\n_editable_impl_acme.py,,\n",
                    "direct_url.json": (
                        '{"url": "file:///src/acme", "dir_info": {"editable": true}}'
                    ),
                },
            )
            assert list_installed_packages(tmp)[0].top_level_modules == []

    def test_deeply_nested_direct_url_is_not_editable(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write_dist_info(
                tmp,
                "acme_ok-1.0.dist-info",
                {
                    "METADATA": "Name: acme_ok\nVersion: 1.0\n\n",
                    "top_level.txt": "acme_ok\n",
                },
            )
            _write_dist_info(
                tmp,
                "acme_deep-1.0.dist-info",
                {
                    "METADATA": "Name: acme_deep\nVersion: 1.0\n\n",
                    "RECORD": "acme_deep/__init__.py,,\n",
                    "direct_url.json": "[" * 100_000 + "]" * 100_000,
                },
            )
            modules = {
                p.name: p.top_level_modules for p in list_installed_packages(tmp)
            }
            assert modules == {"acme_ok": ["acme_ok"], "acme_deep": ["acme_deep"]}

    def test_missing_record_and_top_level_txt(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write_dist_info(
                tmp,
                "acme-1.0.dist-info",
                {"METADATA": "Name: acme\nVersion: 1.0\n\n"},
            )
            assert list_installed_packages(tmp)[0].top_level_modules == []

    def test_record_skips_blank_rows_and_paths_on_another_drive(self):
        other_drive = os.path.abspath(os.sep + "acme_other_drive")
        real_relpath = os.path.relpath

        def relpath(path, start=os.curdir):
            if path.startswith(other_drive):
                raise ValueError("path is on mount 'D:', start on mount 'C:'")
            return real_relpath(path, start)

        with tempfile.TemporaryDirectory() as tmp:
            record = "\n".join(
                [
                    "acme/__init__.py,sha256=abc,10",
                    "",
                    f"{tmp}/acme_absolute/core.py,sha256=abc,10",
                    f"{other_drive}/acme_elsewhere/core.py,sha256=abc,10",
                    "",
                ]
            )
            _write_dist_info(
                tmp,
                "acme-1.0.dist-info",
                {"METADATA": "Name: acme\nVersion: 1.0\n\n", "RECORD": record},
            )
            with patch("os.path.relpath", relpath):
                results = list_installed_packages(tmp)
            assert results[0].top_level_modules == ["acme", "acme_absolute"]

    def test_unreadable_record_gives_no_modules(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write_dist_info(
                tmp,
                "acme_ok-1.0.dist-info",
                {
                    "METADATA": "Name: acme_ok\nVersion: 1.0\n\n",
                    "top_level.txt": "acme_ok\n",
                },
            )
            for name, record in (
                ("acme_latin1", b"acme_latin1/caf\xe9.py,,\n"),
                ("acme_nul", b"acme_nul/__init__.py,,\x00\n"),
                ("acme_quote", b'"acme_quote/__init__.py'),
                ("acme_fields", b"acme_fields/__init__.py,,\nacme_fields/core.py\n"),
            ):
                _write_dist_info(
                    tmp,
                    f"{name}-1.0.dist-info",
                    {
                        "METADATA": f"Name: {name}\nVersion: 1.0\n\n",
                    },
                )
                record_path = os.path.join(tmp, f"{name}-1.0.dist-info", "RECORD")
                with open(record_path, "wb") as f:
                    f.write(record)
            modules = {
                p.name: p.top_level_modules for p in list_installed_packages(tmp)
            }
            assert modules["acme_ok"] == ["acme_ok"]
            assert modules["acme_latin1"] == []
            assert modules["acme_nul"] == []
            assert modules["acme_quote"] == []
            assert modules["acme_fields"] == []

    def test_editable_found_by_pth_does_not_infer_from_record(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            tempfile.TemporaryDirectory() as src,
        ):
            os.makedirs(os.path.join(src, "acme"))
            _write_dist_info(
                tmp,
                "acme-1.0.dist-info",
                {
                    "METADATA": "Name: acme\nVersion: 1.0\n\n",
                    "RECORD": "__editable__.acme-1.0.pth,,\n"
                    "__editable___acme_1_0_finder.py,,\n",
                },
            )
            with open(os.path.join(tmp, "__editable__.acme-1.0.pth"), "w") as f:
                f.write(
                    "import __editable___acme_1_0_finder; "
                    "__editable___acme_1_0_finder.install()\n"
                )
            with open(os.path.join(tmp, "__editable___acme_1_0_finder.py"), "w") as f:
                f.write(
                    "MAPPING: dict[str, str] = "
                    f"{{'acme': {os.path.join(src, 'acme')!r}}}\n"
                )
            pkg = list_installed_packages(tmp)[0]
            assert pkg.editable_origin is not None
            assert pkg.top_level_modules == []
