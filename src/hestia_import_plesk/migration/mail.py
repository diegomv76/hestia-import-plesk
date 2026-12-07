from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import os
import pwd
import grp
import secrets
import string
import subprocess
import tarfile

from ..hestia.client import HestiaClient

DOVECOT_INDEX_FILES = {
    "dovecot.index",
    "dovecot.index.cache",
    "dovecot.index.log",
    "dovecot.index.thread",
    "dovecot-keywords",
    "dovecot.list.index",
    "dovecot.list.index.log",
    "dovecot.mailbox.log",
    "dovecot-quota",
    "dovecot-uidlist",
    "dovecot-uidvalidity",
    "subscriptions",
    "maildirsize",
    "maildirfolder",
}


@dataclass
class MailboxBackupInfo:
    name: str
    entries: int
    files: int
    directories: int
    symlinks: int
    skipped: int
    bytes: int


@dataclass
class MailBackupInfo:
    archive: Path
    mailboxes: list[MailboxBackupInfo]
    entries: int
    files: int
    directories: int
    symlinks: int
    skipped: int
    bytes: int

@dataclass
class MailboxValidation:
    name: str
    expected_files: int
    expected_bytes: int
    actual_files: int
    actual_bytes: int
    messages: int | None = None
    valid: bool = False


@dataclass
class MailMigrationResult:
    mailboxes: list[MailboxValidation]
    valid: bool

class MailMigration:
    """
    Inspecciona y migra mailboxes y contenido Maildir
    desde un backup de Plesk hacia Hestia.

    El backup es un TAR comprimido con Zstandard.
    """

    def __init__(
        self,
        archive: Path,
        domain: str,
        mailboxes: list[str],
        hestia_user: str,
        hestia_client: HestiaClient | None = None,
    ) -> None:
        self.archive = archive.resolve()
        self.domain = domain
        self.mailboxes = mailboxes
        self.hestia_user = hestia_user
        self.hestia_client = hestia_client
        self.created_mailboxes: list[str] = []
        self.mail_domain_created = False

    def _get_ids(self) -> tuple[int, int, int]:
        try:
            user_info = pwd.getpwnam(self.hestia_user)
        except KeyError as exc:
            raise RuntimeError(
                f"No existe el usuario Hestia: {self.hestia_user}"
            ) from exc

        try:
            mail_group = grp.getgrnam("mail")
        except KeyError as exc:
            raise RuntimeError(
                "No existe el grupo mail en el sistema."
            ) from exc

        return (
            user_info.pw_uid,
            user_info.pw_gid,
            mail_group.gr_gid,
        )

    def _tar_stream(self):
        process = subprocess.Popen(
            ["zstd", "-dc", str(self.archive)],
            stdout=subprocess.PIPE,
        )

        if process.stdout is None:
            process.kill()
            raise RuntimeError(
                "No se pudo abrir la salida de zstd."
            )

        tar = tarfile.open(
            fileobj=process.stdout,
            mode="r|",
        )

        return process, tar

    def _is_mailbox(self, name: str) -> str | None:
        for mailbox in self.mailboxes:
            prefix = f"{mailbox}/Maildir/"
            if name.startswith(prefix):
                return mailbox

        return None

    @staticmethod
    def _is_dovecot_metadata(relative_path: str) -> bool:
        name = Path(relative_path).name

        if name in DOVECOT_INDEX_FILES:
            return True

        if name.startswith("dovecot-uidvalidity."):
            return True

        if name.startswith("dovecot.index.log."):
            return True

        return False

    def inspect(self) -> MailBackupInfo:
        stats = {
            mailbox: {
                "entries": 0,
                "files": 0,
                "directories": 0,
                "symlinks": 0,
                "skipped": 0,
                "bytes": 0,
            }
            for mailbox in self.mailboxes
        }

        process, tar = self._tar_stream()

        try:
            for member in tar:
                mailbox = self._is_mailbox(member.name)

                if mailbox is None:
                    continue

                relative = member.name[
                    len(f"{mailbox}/Maildir/") :
                ]

                if not relative:
                    continue

                item = stats[mailbox]
                item["entries"] += 1

                if self._is_dovecot_metadata(relative):
                    item["skipped"] += 1
                    continue

                if member.isfile():
                    item["files"] += 1
                    item["bytes"] += member.size

                elif member.isdir():
                    item["directories"] += 1

                elif member.issym():
                    item["symlinks"] += 1

                else:
                    item["skipped"] += 1

        finally:
            tar.close()

            if process.stdout is not None:
                process.stdout.close()

            returncode = process.wait()

            if returncode != 0:
                raise RuntimeError(
                    f"zstd terminó con código {returncode}."
                )

        mailbox_info = [
            MailboxBackupInfo(
                name=mailbox,
                entries=data["entries"],
                files=data["files"],
                directories=data["directories"],
                symlinks=data["symlinks"],
                skipped=data["skipped"],
                bytes=data["bytes"],
            )
            for mailbox, data in stats.items()
        ]

        return MailBackupInfo(
            archive=self.archive,
            mailboxes=mailbox_info,
            entries=sum(x.entries for x in mailbox_info),
            files=sum(x.files for x in mailbox_info),
            directories=sum(x.directories for x in mailbox_info),
            symlinks=sum(x.symlinks for x in mailbox_info),
            skipped=sum(x.skipped for x in mailbox_info),
            bytes=sum(x.bytes for x in mailbox_info),
        )

    @staticmethod
    def _generate_password(length: int = 24) -> str:
        alphabet = (
            string.ascii_letters
            + string.digits
            + "!@#$%^&*_-+="
        )

        while True:
            password = "".join(
                secrets.choice(alphabet)
                for _ in range(length)
            )

            if (
                any(c.isupper() for c in password)
                and any(c.islower() for c in password)
                and any(c.isdigit() for c in password)
                and any(c in "!@#$%^&*_-+=" for c in password)
            ):
                return password

    # ------------------------------------------------------------------
    # PRE-FLIGHT
    # ------------------------------------------------------------------

    def preflight(self) -> MailBackupInfo:
        """
        Genera el inventario del backup y ejecuta las validaciones
        previas de MAIL sin modificar Hestia.
        """

        if not self.archive.exists():
            raise RuntimeError(
                f"No existe el backup MAIL: {self.archive}"
            )

        if not self.archive.is_file():
            raise RuntimeError(
                f"El backup MAIL no es un archivo: {self.archive}"
            )

        if not self.mailboxes:
            raise RuntimeError(
                "No se detectaron mailboxes para migrar."
            )

        # Verificar usuario Hestia y grupo mail.
        self._get_ids()

        # Verificar que las cuentas destino no existan.
        self._preflight()

        # Inventariar el contenido del backup sin modificar nada.
        info = self.inspect()

        # Comprobar que cada mailbox esperado tenga contenido
        # registrado en el backup.
        detected = {
            mailbox.name
            for mailbox in info.mailboxes
            if mailbox.entries > 0
        }

        missing = [
            mailbox
            for mailbox in self.mailboxes
            if mailbox not in detected
        ]

        if missing:
            addresses = ", ".join(
                f"{mailbox}@{self.domain}"
                for mailbox in missing
            )

            raise RuntimeError(
                "Los siguientes mailboxes no tienen contenido "
                f"en el backup: {addresses}"
            )

        return info

    def _create_mailbox(
        self,
        mailbox: str,
        password: str,
    ) -> None:
        result = subprocess.run(
            [
                "sudo",
                "/usr/local/hestia/bin/v-add-mail-account",
                self.hestia_user,
                self.domain,
                mailbox,
                password,
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        if result.returncode != 0:
            raise RuntimeError(
                "No se pudo crear el mailbox "
                f"{mailbox}@{self.domain}:\n"
                f"{result.stderr}"
            )

    def _prepare_mailbox(self, mailbox: str) -> Path:
        destination = (
            Path("/home")
            / self.hestia_user
            / "mail"
            / self.domain
            / mailbox
        )

        if not destination.is_dir():
            raise RuntimeError(
                "Hestia no creó correctamente el mailbox: "
                f"{destination}"
            )

        return destination

    def _copy_mailbox(
        self,
        tar: tarfile.TarFile,
        member: tarfile.TarInfo,
        mailbox: str,
        destination: Path,
        user_uid: int,
        user_gid: int,
        mail_gid: int,
    ) -> tuple[int, int, int, int]:
        prefix = f"{mailbox}/Maildir/"

        relative = member.name[len(prefix):]

        if not relative:
            return 0, 0, 0, 0

        if self._is_dovecot_metadata(relative):
            return 0, 0, 0, 1

        target = destination / relative

        target_resolved = target.resolve()

        try:
            target_resolved.relative_to(destination.resolve())
        except ValueError as exc:
            raise RuntimeError(
                "Ruta insegura detectada en el backup: "
                f"{member.name}"
            ) from exc

        if member.isdir():
            target.mkdir(
                parents=True,
                exist_ok=True,
            )

            os.chmod(
                target,
                member.mode & 0o7777,
            )

            os.chown(
                target,
                user_uid,
                mail_gid,
            )

            os.utime(
                target,
                (member.mtime, member.mtime),
                follow_symlinks=False,
            )

            return 1, 0, 1, 0

        if member.isfile():
            target.parent.mkdir(
                parents=True,
                exist_ok=True,
            )

            source = tar.extractfile(member)

            if source is None:
                raise RuntimeError(
                    "No se pudo leer el archivo del TAR: "
                    f"{member.name}"
                )

            with source, open(target, "wb") as output:
                while True:
                    chunk = source.read(1024 * 1024)

                    if not chunk:
                        break

                    output.write(chunk)

            os.chmod(
                target,
                member.mode & 0o7777,
            )

            os.chown(
                target,
                user_uid,
                mail_gid,
            )

            os.utime(
                target,
                (member.mtime, member.mtime),
                follow_symlinks=False,
            )

            return 1, 1, 0, 0

        if member.issym():
            target.parent.mkdir(
                parents=True,
                exist_ok=True,
            )

            if target.exists() or target.is_symlink():
                target.unlink()

            os.symlink(
                member.linkname,
                target,
            )

            os.lchown(
                target,
                user_uid,
                mail_gid,
            )

            return 1, 0, 0, 0

        return 1, 0, 0, 1

    def _preflight(self) -> None:
        """
        Verifica conflictos de correo en Hestia.

        Si el dominio de correo no existe todavía, no es un error:
        será creado durante la migración.
        """

        if self.hestia_client is None:
            raise RuntimeError(
                "Se necesita HestiaClient para ejecutar el preflight."
            )

        # ----------------------------------------------------------
        # MAIL DOMAIN
        # ----------------------------------------------------------

        if not self.hestia_client.mail_domain_exists(
            self.hestia_user,
            self.domain,
        ):
            print(
                f"Mail domain {self.domain}: "
                "no existe, será creado."
            )
            return

        # ----------------------------------------------------------
        # MAILBOXES
        # ----------------------------------------------------------

        accounts = self.hestia_client.list_mail_accounts(
            self.hestia_user,
            self.domain,
        )

        existing = [
            mailbox
            for mailbox in self.mailboxes
            if mailbox in accounts
        ]

        if existing:
            addresses = ", ".join(
                f"{mailbox}@{self.domain}"
                for mailbox in existing
            )

            raise RuntimeError(
                "Los siguientes mailboxes ya existen en Hestia: "
                f"{addresses}"
            )

    def _rollback(self) -> None:
        """
        Elimina únicamente los recursos creados
        por esta ejecución de la migración.
        """

        if self.hestia_client is None:
            return

        if (
            not self.created_mailboxes
            and not self.mail_domain_created
        ):
            return

        print()
        print("ROLLBACK")
        print("----------------------------------------")

        # ----------------------------------------------------------
        # ELIMINAR MAILBOXES
        # ----------------------------------------------------------

        for mailbox in reversed(self.created_mailboxes):

            print(
                f"Eliminando mailbox: "
                f"{mailbox}@{self.domain}"
            )

            try:

                self.hestia_client.delete_mail_account(
                    self.hestia_user,
                    self.domain,
                    mailbox,
                )

            except Exception as exc:

                print(
                    f"ERROR eliminando "
                    f"{mailbox}@{self.domain}: {exc}"
                )

        self.created_mailboxes.clear()

        # ----------------------------------------------------------
        # ELIMINAR MAIL DOMAIN
        # ----------------------------------------------------------

        if self.mail_domain_created:

            print(
                f"Eliminando mail domain: "
                f"{self.domain}"
            )

            try:

                self.hestia_client.delete_mail_domain(
                    self.hestia_user,
                    self.domain,
                )

            except Exception as exc:

                print(
                    f"ERROR eliminando mail domain "
                    f"{self.domain}: {exc}"
                )

            self.mail_domain_created = False

    def _validate_mailbox(
        self,
        mailbox: str,
        expected: MailboxBackupInfo,
    ) -> MailboxValidation:
        """
        Compara el contenido migrado contra el inventario
        obtenido del backup.
        """

        destination = (
            Path("/home")
            / self.hestia_user
            / "mail"
            / self.domain
            / mailbox
        )

        actual_files = 0
        actual_bytes = 0

        if not destination.is_dir():
            return MailboxValidation(
                name=mailbox,
                expected_files=expected.files,
                expected_bytes=expected.bytes,
                actual_files=0,
                actual_bytes=0,
                messages=None,
                valid=False,
            )

        for root, dirs, files in os.walk(destination):

            for filename in files:

                if self._is_dovecot_metadata(filename):
                    continue

                path = Path(root) / filename

                try:
                    actual_files += 1
                    actual_bytes += path.stat().st_size

                except FileNotFoundError:
                    continue

        messages = None

        try:
            result = subprocess.run(
            [
                    "doveadm",
                    "mailbox",
                    "status",
                    "-u",
                    f"{mailbox}@{self.domain}",
                    "messages",
                    "vsize",
                    "INBOX",
                ],
                capture_output=True,
                text=True,
                check=False,
            )

            if result.returncode == 0:

                for field in result.stdout.split():

                    if field.startswith("messages="):

                        messages = int(
                            field.split("=", 1)[1]
                        )

                        break

        except Exception:
            messages = None

        valid = (
            actual_files == expected.files
            and actual_bytes == expected.bytes
        )

        return MailboxValidation(
            name=mailbox,
            expected_files=expected.files,
            expected_bytes=expected.bytes,
            actual_files=actual_files,
            actual_bytes=actual_bytes,
            messages=messages,
            valid=valid,
        )

    def _validate(
        self,
        expected_info: MailBackupInfo,
    ) -> MailMigrationResult:
        """
        Valida todos los mailboxes migrados.
        """

        validations: list[MailboxValidation] = []

        expected_by_name = {
            mailbox.name: mailbox
            for mailbox in expected_info.mailboxes
        }

        print()
        print("VALIDATION")
        print("----------------------------------------")

        for mailbox in self.mailboxes:

            expected = expected_by_name.get(mailbox)

            if expected is None:

                validations.append(
                    MailboxValidation(
                        name=mailbox,
                        expected_files=0,
                        expected_bytes=0,
                        actual_files=0,
                        actual_bytes=0,
                        messages=None,
                        valid=False,
                    )
                )

                print(
                    f"{mailbox:<12} "
                    f"ERROR: no existe en el inventario"
                )

                continue

            result = self._validate_mailbox(
                mailbox,
                expected,
            )

            validations.append(result)

            status = "OK" if result.valid else "ERROR"

            messages_text = (
                str(result.messages)
                if result.messages is not None
                else "N/A"
            )

            print(
                f"{mailbox:<12} "
                f"files={result.actual_files}/"
                f"{result.expected_files} "
                f"bytes={result.actual_bytes:,}/"
                f"{result.expected_bytes:,} "
                f"messages={messages_text} "
                f"{status}"
            )

        valid = all(
            item.valid
            for item in validations
        )

        return MailMigrationResult(
            mailboxes=validations,
            valid=valid,
        )

    def migrate(
        self,
        dry_run: bool = True,
    ) -> MailBackupInfo:

        info = self.inspect()

        print()
        print("MailMigration")
        print("----------------------------------------")
        print(
            f"Modo       : "
            f"{'DRY-RUN' if dry_run else 'MIGRACIÓN'}"
        )
        print(f"Dominio    : {self.domain}")
        print(f"Archive    : {self.archive}")
        print()

        print("MAILBOXES")
        print("--------")

        for mailbox in info.mailboxes:
            print(
                f"{mailbox.name:<12} "
                f"files={mailbox.files:<7} "
                f"dirs={mailbox.directories:<5} "
                f"skipped={mailbox.skipped:<5} "
                f"bytes={mailbox.bytes:,}"
            )

        print()
        print("TOTAL")
        print("-----")
        print(f"Files       : {info.files}")
        print(f"Directories : {info.directories}")
        print(f"Skipped     : {info.skipped}")
        print(f"Bytes       : {info.bytes:,}")

        if dry_run:
            print("----------------------------------------")
            print("DRY-RUN: no se realizaron cambios en Hestia.")
            return info

        # --------------------------------------------------------------
        # PREFLIGHT
        # --------------------------------------------------------------

        self._preflight()

        passwords: dict[str, str] = {}

        try:

            # --------------------------------------------------------------
            # CREAR MAIL DOMAIN
            # --------------------------------------------------------------

            if not self.hestia_client.mail_domain_exists(
                self.hestia_user,
                self.domain,
            ):
                print()
                print(
                    f"Creando mail domain: {self.domain}"
                )

                self.hestia_client.add_mail_domain(
                    self.hestia_user,
                    self.domain,
                )

            self.mail_domain_created = True

            # ----------------------------------------------------------
            # HESTIA IDS
            # ----------------------------------------------------------

            user_uid, user_gid, mail_gid = self._get_ids()

            # ----------------------------------------------------------
            # CREAR MAILBOXES
            # ----------------------------------------------------------

            for mailbox in self.mailboxes:

                password = self._generate_password()
                passwords[mailbox] = password

                print()
                print(
                    f"Creando mailbox: "
                    f"{mailbox}@{self.domain}"
                )

                self._create_mailbox(
                    mailbox=mailbox,
                    password=password,
                )

                # Lo registramos inmediatamente después de crearlo.
                # Así también podemos hacer rollback si falla
                # _prepare_mailbox().
                self.created_mailboxes.append(mailbox)

                self._prepare_mailbox(mailbox)

            # ----------------------------------------------------------
            # COPIAR MAILDIR
            # ----------------------------------------------------------

            process, tar = self._tar_stream()

            processed = 0
            files = 0
            directories = 0
            symlinks = 0
            skipped = 0
            bytes_total = 0

            try:

                for member in tar:

                    mailbox = self._is_mailbox(
                        member.name
                    )

                    if mailbox is None:
                        continue

                    prefix = f"{mailbox}/Maildir/"

                    relative = member.name[
                        len(prefix):
                    ]

                    if not relative:
                        continue

                    if self._is_dovecot_metadata(
                        relative
                    ):
                        skipped += 1
                        continue

                    p, f, d, s = self._copy_mailbox(
                        tar=tar,
                        member=member,
                        mailbox=mailbox,
                        destination=(
                            Path("/home")
                            / self.hestia_user
                            / "mail"
                            / self.domain
                            / mailbox
                        ),
                        user_uid=user_uid,
                        user_gid=user_gid,
                        mail_gid=mail_gid,
                    )

                    processed += p
                    files += f
                    directories += d

                    if member.issym():
                        symlinks += 1

                    skipped += s

                    if member.isfile():
                        bytes_total += member.size

            finally:

                tar.close()

                if process.stdout is not None:
                    process.stdout.close()

                returncode = process.wait()

                if returncode != 0:
                    raise RuntimeError(
                        f"zstd terminó con código {returncode}."
                    )

            # ----------------------------------------------------------
            # RESUMEN DE IMPORTACIÓN
            # ----------------------------------------------------------

            print()
            print("MAIL IMPORT")
            print("----------------------------------------")
            print(f"Entradas   : {processed}")
            print(f"Archivos   : {files}")
            print(f"Directorios: {directories}")
            print(f"Symlinks   : {symlinks}")
            print(f"Skipped    : {skipped}")
            print(f"Bytes      : {bytes_total:,}")

            # ----------------------------------------------------------
            # VALIDATION
            # ----------------------------------------------------------

            validation = self._validate(info)

            if not validation.valid:
                raise RuntimeError(
                    "La validación de la migración de correo "
                    "falló."
                )

            # ----------------------------------------------------------
            # PASSWORDS
            # ----------------------------------------------------------

            print()
            print("PASSWORDS")
            print("---------")

            for mailbox, password in passwords.items():
                print(
                    f"{mailbox}@{self.domain} : {password}"
                )

            print()
            print("----------------------------------------")
            print("MIGRACIÓN VALIDADA CORRECTAMENTE")
            print("----------------------------------------")

            return info

        except Exception:

            print()
            print(
                "ERROR durante la migración de correo."
            )

            self._rollback()

            raise
