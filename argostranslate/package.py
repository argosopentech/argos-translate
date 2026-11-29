from __future__ import annotations

import copy
import hashlib
import json
import shutil
import urllib.request
import zipfile
from http.client import HTTPException
from pathlib import Path
from tempfile import mkdtemp
from threading import RLock

import packaging.version

from argostranslate import networking, settings
from argostranslate.tokenizer import BPETokenizer, SentencePieceTokenizer, Tokenizer
from argostranslate.utils import error, info, warning

"""
## `package` module example usage
```
from argostranslate import package

# Update package definitions from remote
package.update_package_index()

# Load available packages from local package index
available_packages = package.get_available_packages()

# Download and install all available packages
for available_package in available_packages:
    download_path = available_package.download()
    package.install_from_path(download_path)
```
"""

# Threading logic
# Protect package changes and language graph publication. Reentrant because
# graph construction reads packages, and package changes clear the graph cache.
package_lock = RLock()


class IPackage:
    """A package, can be either installed locally or available from a remote package index.

    Attributes:
        package_path: The path to the installed package. None if not installed.

        package_version: The version of the package.

        argos_version: The version of Argos Translate the package is intended for.

        from_code: The code of the language the package translates from.

        from_name: Human readable name of the language the package translates from.

        to_code: The code of the language the package translates to.

        to_name: Human readable name of the language the package translates to.

        links: A list of links to download the package


    Packages are a zip archive of a directory with metadata.json
    in its root the .argosmodel file extension. By default, an
    OpenNMT CTranslate2 directory named model/ is expected in the root directory
    along with a sentencepiece model named sentencepiece.model or a bpe.model
    for tokenizing. Sentence boundary detection data may also be included,
    for example in a minisbd/ or stanza/ directory.
    Packages may also optionally have a README.md in the root.

    from_code and to_code should be ISO 639 codes if applicable.

    Example ``metadata.json``::

        {
            "package_version": "1.0",
            "argos_version": "1.0",
            "from_code": "en",
            "from_name": "English",
            "to_code": "es",
            "to_name": "Spanish",
            "links": ["https://example.com/en_es.argosmodel"]
        }
    """

    code: str
    package_path: Path
    package_version: str
    argos_version: str
    from_code: str
    from_name: str
    from_codes: list
    to_code: str
    to_codes: list
    to_name: str
    type: str
    languages: list
    dependencies: list
    source_languages: list
    target_languages: list
    links: list[str]

    def load_metadata_from_json(self, metadata):
        """Loads package metadata from a JSON object.

        Args:
            metadata: A json object from json.load

        """
        self.code = metadata.get("code")
        self.package_version = metadata.get("package_version", "")
        self.argos_version = metadata.get("argos_version", "")
        self.from_code = metadata.get("from_code")
        self.from_name = metadata.get("from_name", "")
        self.from_codes = metadata.get("from_codes", list())
        self.to_code = metadata.get("to_code")
        self.to_codes = metadata.get("to_codes", list())
        self.to_name = metadata.get("to_name", "")
        self.links = metadata.get("links", list())
        self.type = metadata.get("type", "translate")
        self.languages = metadata.get("languages", list())
        self.dependencies = metadata.get("dependencies", list())
        self.source_languages = copy.deepcopy(metadata.get("source_languages", []))
        self.target_languages = copy.deepcopy(metadata.get("target_languages", []))
        self.target_prefix = metadata.get("target_prefix", "")

        # Add all package source and target languages to
        # source_languages and target_languages
        if self.from_code or self.from_name:
            from_lang = dict()
            if self.from_code is not None:
                from_lang["code"] = self.from_code
            if self.from_name is not None:
                from_lang["name"] = self.from_name
            self.source_languages.append(from_lang)
        if self.to_code or self.to_name:
            to_lang = dict()
            if self.to_code is not None:
                to_lang["code"] = self.to_code
            if self.to_name is not None:
                to_lang["name"] = self.to_name
            self.target_languages.append(to_lang)
        self.source_languages += copy.deepcopy(self.languages)
        self.target_languages += copy.deepcopy(self.languages)

    def get_readme(self) -> str | None:
        """Returns the text of the README.md in this package.

        Returns:
            The text of the package README.md, None
                if README.md can't be read

        """
        raise NotImplementedError()

    def get_description(self):
        raise NotImplementedError()

    def __eq__(self, other):
        return (
            self.package_version == other.package_version
            and self.argos_version == other.argos_version
            and self.from_code == other.from_code
            and self.from_name == other.from_name
            and self.to_code == other.to_code
            and self.to_name == other.to_name
        )

    def __repr__(self):
        if len(self.from_name) > 0 and len(self.to_name) > 0:
            return "{} -> {}".format(self.from_name, self.to_name)
        elif self.type:
            return self.type
        return ""

    def __str__(self):
        return repr(self).replace("->", "→")


class Package(IPackage):
    """An installed package"""

    packaged_sbd_path: Path | None
    tokenizer: Tokenizer

    def __init__(self, package_path: Path):
        """Create a new Package from path.

        Args:
            package_path: Path to installed package directory.

        """
        if type(package_path) == str:
            # Convert strings to pathlib.Path objects
            package_path = Path(package_path)
        self.package_path = package_path
        metadata_path = package_path / "metadata.json"
        if not metadata_path.exists():
            raise FileNotFoundError(
                "Error opening package at " + str(metadata_path) + " no metadata.json"
            )
        with open(metadata_path) as metadata_file:
            metadata = json.load(metadata_file)
            self.load_metadata_from_json(metadata)

        minisbd_package = package_path / "minisbd"
        stanza_package = package_path / "stanza"
        spacy_package = package_path / "spacy"

        if (
            minisbd_package.exists()
        ):  # MiniSBD model within the package (prioritize over stanza if both are there)
            self.packaged_sbd_path = minisbd_package
        elif stanza_package.exists():  # Stanza tokenizer within the package
            self.packaged_sbd_path = stanza_package
        elif (
            spacy_package.exists()
        ):  # Explicit/language-specific spacy model within the package
            self.packaged_sbd_path = spacy_package
        else:  # None if no sbd package embedded in the argos package (will default to cache)
            self.packaged_sbd_path = None

        sp_model_path = package_path / "sentencepiece.model"
        bpe_model_path = package_path / "bpe.model"

        if sp_model_path.exists():
            self.tokenizer = SentencePieceTokenizer(sp_model_path)
        elif bpe_model_path.exists():
            self.tokenizer = BPETokenizer(bpe_model_path, self.from_code, self.to_code)

    def update(self):
        """Update the package if a newer version is available."""
        for available_package in get_available_packages():
            if (
                available_package.from_code != self.from_code
                or available_package.to_code != self.to_code
                or packaging.version.parse(available_package.package_version)
                <= packaging.version.parse(self.package_version)
            ):
                continue
            new_package_path = available_package.download()
            from argostranslate.translate import get_installed_languages

            # Staging lives inside the install filesystem, even when package_data_dir
            # is a mount point. Keep it hidden from directory enumeration until cleanup.
            with package_lock:
                staging = Path(
                    mkdtemp(prefix="argos-update-", dir=settings.package_data_dir)
                )
                backup = None
                published = False
                try:
                    unpacked = staging / "new"
                    unpacked.mkdir()
                    with zipfile.ZipFile(new_package_path) as archive:
                        archive.extractall(unpacked)
                    replacements = get_installed_packages(unpacked)
                    if len(replacements) != 1 or any(
                        getattr(replacements[0], field)
                        != getattr(available_package, field)
                        for field in ("type", "from_code", "to_code", "package_version")
                    ):
                        raise ValueError(
                            "Update archive does not contain the requested package"
                        )
                    replacement = replacements[0]
                    destination = (
                        settings.package_data_dir / replacement.package_path.name
                    )
                    if (
                        destination.exists()
                        and destination.resolve() != self.package_path.resolve()
                    ):
                        raise FileExistsError(
                            f"Update destination already exists: {destination}"
                        )
                    # Additional package_dirs can be on another filesystem. Keep the
                    # previous model beside its original path so rollback is a rename.
                    backup = Path(
                        mkdtemp(
                            prefix="argos-update-previous-",
                            dir=self.package_path.parent,
                        )
                    )
                    backup.rmdir()
                    self.package_path.rename(backup)
                    try:
                        replacement.package_path.rename(destination)
                    except BaseException:
                        try:
                            backup.rename(self.package_path)
                        except OSError as err:
                            get_installed_languages.cache_clear()
                            raise RuntimeError(
                                f"Could not restore the old package; it is retained at {backup}"
                            ) from err
                        raise
                    get_installed_languages.cache_clear()
                    published = True
                finally:
                    try:
                        if published and backup is not None:
                            shutil.rmtree(backup)
                    finally:
                        # A failed rollback leaves a complete, discoverable old Package
                        # at backup; only the separate unpacking directory is discarded.
                        shutil.rmtree(staging)

    def get_readme(self) -> str | None:
        """Returns the text of the README.md in this package.

        Returns:
            The text of the package README.md, None
                if README.md can't be read

        """
        readme_path = self.package_path / "README.md"
        if not readme_path.exists():
            return None
        with open(readme_path, "r") as readme_file:
            return readme_file.read()

    def get_description(self):
        return self.get_readme()


def install_from_path(path: Path):
    """Install a package file (zip archive ending in .argosmodel).

    Args:
        path: The path to the .argosmodel file to install.

    """
    with package_lock:
        if not zipfile.is_zipfile(path):
            raise Exception("Not a valid Argos Model (must be a zip archive)")
        with zipfile.ZipFile(path, "r") as zipf:
            zipf.extractall(path=settings.package_data_dir)

        # Clear language cache after package installation
        from argostranslate.translate import get_installed_languages

        get_installed_languages.cache_clear()


class AvailablePackage(IPackage):
    """A package available for download and installation"""

    def __init__(self, metadata):
        """Creates a new AvailablePackage from a metadata object"""
        self.load_metadata_from_json(metadata)

    def download(self) -> Path:
        """Downloads the AvailablePackage and returns its path"""
        # A retained download must not stand in for a newer model or a different
        # package with the same language pair. Hash metadata rather than putting
        # arbitrary version strings or URLs into the filesystem path.
        cache_key = json.dumps(
            [self.code, self.package_version, self.argos_version, self.links]
        ).encode("utf-8")
        digest = hashlib.sha256(cache_key).hexdigest()
        filename = f"{argospm_package_name(self)}-{digest}.argosmodel"
        """
        # Install sbd package if needed
        if self.type == "translate" and not settings.stanza_available:
            if (
                len(list(filter(lambda x: x.type == "sbd", get_installed_packages())))
                == 0
            ):
                # No sbd packages are installed, download all available
                sbd_packages = filter(
                    lambda x: x.type == "sbd", get_available_packages()
                )
                for sbd_package in sbd_packages:
                    download_path = sbd_package.download()
                    install_from_path(download_path)
        """
        filepath = settings.downloads_dir / filename
        if not filepath.exists():
            data = networking.get_from(self.links)
            if data is None:
                raise Exception(f"Download failed for {str(self)}")
            with open(filepath, "wb") as f:
                f.write(data)
        return filepath

    def install(self):
        download_path = self.download()
        install_from_path(download_path)
        download_path.unlink()

    def get_description(self):
        return "{} → {}".format(self.from_name, self.to_name)


def uninstall(pkg: Package):
    """Uninstalls a package.

    Args:
        pkg: The package to uninstall

    """
    with package_lock:
        shutil.rmtree(pkg.package_path)

        # Clear language cache after package uninstallation
        from argostranslate.translate import get_installed_languages

        get_installed_languages.cache_clear()


def get_installed_packages(path: Path = None) -> list[Package]:
    """Return a list of installed Packages

    Searches the configured package directories by default, normally
    ``~/.local/share/argos-translate/packages``. ``ARGOS_PACKAGES_DIR``
    overrides the installed package directory; XDG data overrides also apply.
    An explicit path searches only that directory.

    Args:
        path: Path to look for installed package directories in.
            Defaults to the path in settings module.

    """
    with package_lock:
        to_return = []
        packages_path = settings.package_dirs if path is None else [Path(path)]
        for directory in packages_path:
            for path in directory.iterdir():
                if path.is_dir():
                    to_return.append(Package(path))
        return to_return


def update_package_index():
    """Downloads the remote package index, retrying download failures three times.

    After four failed attempts, the last download error is propagated.
    """
    with package_lock:
        for attempt in range(4):
            try:
                with urllib.request.urlopen(settings.remote_package_index) as response:
                    data = response.read()
                break
            except (OSError, HTTPException) as err:
                if attempt == 3:
                    raise
                error(err)
        with open(settings.local_package_index, "wb") as f:
            f.write(data)


def get_available_packages() -> list[AvailablePackage]:
    """Returns available packages, fetching a missing index with bounded retries.

    Download and index parsing errors are propagated to the caller.
    """
    try:
        with open(settings.local_package_index) as index_file:
            index = json.load(index_file)
    except FileNotFoundError:
        update_package_index()
        with open(settings.local_package_index) as index_file:
            index = json.load(index_file)
    return [AvailablePackage(metadata) for metadata in index]


def argospm_package_name(pkg: IPackage) -> str:
    """Gets argospm name of an IPackage.

    Args:
        The package to get the name of.

    Returns:
        Package name for argospm
    """
    to_return = pkg.type
    if pkg.from_code and pkg.to_code:
        to_return += "-" + pkg.from_code + "_" + pkg.to_code
    return to_return


def install_package_for_language_pair(from_code: str, to_code: str) -> bool:
    """Installs the necessary package to translate between a pair of languages

    Args:
        from_code (str): The ISO 639 code for the language being translated from
        to_code (str): The ISO 639 code for the language being translated to

    Returns:
        True if the package was installed successfully,
        False if the installation failed or was not possible
    """
    available_packages = get_available_packages()
    try:
        package_to_install = next(
            filter(
                lambda x: x.from_code == from_code and x.to_code == to_code,
                available_packages,
            )
        )
    except StopIteration:
        return False

    install_from_path(package_to_install.download())
    return True


def load_available_packages() -> list[AvailablePackage]:
    """Deprecated 1.2, use get_available_packages"""
    info(
        "Using deprecated function load_available_packages, use get_available_packages instead"
    )
    return get_available_packages()
