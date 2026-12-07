from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import os
import pwd
import grp
import subprocess
import tarfile


@dataclass
class WebBackupInfo:
    archive: Path
    web_root: str
    entries: int
    bytes: int


class WebMigration:
    """
    Inspecciona y prepara la migración de los archivos web
    desde un backup de Plesk hacia la estructura de Hestia.

    El backup es un TAR comprimido con Zstandard.
    """

    def __init__(
        self,
        archive: Path,
        web_root: str,
        hestia_user: str | None = None,
    ) -> None:
        self.archive = archive
        self.web_root = web_root.strip("/")
        self.hestia_user = hestia_user

    def _get_hestia_ids(self) -> tuple[int, int]:
        if not self.hestia_user:
            raise RuntimeError(
                "No se especificó el usuario Hestia."
            )

        try:
            user_info = pwd.getpwnam(self.hestia_user)
        except KeyError as exc:
            raise RuntimeError(
                f"No existe el usuario Hestia: {self.hestia_user}"
            ) from exc

        try:
            group_info = grp.getgrnam(self.hestia_user)
        except KeyError as exc:
            raise RuntimeError(
                f"No existe el grupo Hestia: {self.hestia_user}"
            ) from exc

        return user_info.pw_uid, group_info.gr_gid

    def _get_www_data_gid(self) -> int:
        try:
            return grp.getgrnam("www-data").gr_gid
        except KeyError as exc:
            raise RuntimeError(
                "No existe el grupo www-data en el sistema."
            ) from exc

    def _tar_listing(self):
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

    def inspect(self) -> WebBackupInfo:
        """
        Inspecciona el web root dentro del backup sin extraerlo.
        """

        prefix = f"{self.web_root}/"

        entries = 0
        total_bytes = 0

        process, tar = self._tar_listing()

        try:
            for member in tar:
                if not (
                    member.name == self.web_root
                    or member.name.startswith(prefix)
                ):
                    continue

                entries += 1

                if member.isfile():
                    total_bytes += member.size

        finally:
            tar.close()

            if process.stdout is not None:
                process.stdout.close()

            returncode = process.wait()

            if returncode != 0 and returncode != -13:
                raise RuntimeError(
                    f"zstd terminó con código {returncode}."
                )

        return WebBackupInfo(
            archive=self.archive,
            web_root=self.web_root,
            entries=entries,
            bytes=total_bytes,
        )

    def preflight(self) -> WebBackupInfo:
        """
        Ejecuta las validaciones previas de WEB sin modificar Hestia.

        Verifica que el backup pueda ser inspeccionado y que
        el usuario/grupo necesarios para la migración existan.
        """

        if not self.archive.exists():
            raise RuntimeError(
                f"No existe el backup WEB: {self.archive}"
            )

        if not self.archive.is_file():
            raise RuntimeError(
                f"El backup WEB no es un archivo: {self.archive}"
            )

        if not self.web_root:
            raise RuntimeError(
                "No se especificó el web_root del backup."
            )

        # Verificar usuario y grupo Hestia.
        self._get_hestia_ids()

        # Verificar grupo utilizado por Hestia para el contenido web.
        self._get_www_data_gid()

        # Inspeccionar el TAR sin extraerlo.
        info = self.inspect()

        if info.entries == 0:
            raise RuntimeError(
                f"No se encontró contenido para "
                f"'{self.web_root}' dentro del backup WEB."
            )

        return info

    def validate(self, destination: Path) -> None:
        """
        Valida que el contenido migrado coincida con el contenido
        existente en el TAR de backup.
        """

        destination = Path(destination)


        if not destination.exists():
            raise RuntimeError(
                f"El destino no existe: {destination}"
            )

        expected_entries = 0
        expected_files = 0
        expected_dirs = 0
        expected_symlinks = 0
        expected_bytes = 0

        # La raíz del destino representa la entrada "public_html/"
        # existente en el TAR.

        actual_entries = 1
        actual_files = 0
        actual_dirs = 1
        actual_symlinks = 0
        actual_bytes = 0

        print()
        print("WEB VALIDATION")
        print("--------------")
        print(f"Destination: {destination}")

        # ---------------------------------------------------------
        # 1. Inventario esperado desde el TAR
        # ---------------------------------------------------------

        process, tar = self._tar_listing()

        try:
            for member in tar:
                name = member.name.rstrip("/")

                if name != self.web_root and not name.startswith(
                    self.web_root + "/"
                ):
                    continue

                expected_entries += 1

                if member.isdir():
                    expected_dirs += 1

                elif member.isfile():
                    expected_files += 1
                    expected_bytes += member.size

                elif member.issym():
                    expected_symlinks += 1

        finally:
            tar.close()

            if process.stdout is not None:
                process.stdout.close()

            returncode = process.wait()

            if returncode != 0 and returncode != -13:
                raise RuntimeError(
                    "Error leyendo el backup durante la validación."
                )

        # ---------------------------------------------------------
        # 2. Inventario real del destino
        # ---------------------------------------------------------

        for root, dirs, files in os.walk(
            destination,
            topdown=True,
            followlinks=False,
        ):
            root_path = Path(root)

            for dirname in dirs:
                path = root_path / dirname

                if path.is_symlink():
                    actual_symlinks += 1
                else:
                    actual_dirs += 1

                actual_entries += 1

            for filename in files:
                path = root_path / filename

                if path.is_symlink():
                    actual_symlinks += 1
                    actual_entries += 1
                    continue

                if path.is_file():
                    actual_files += 1
                    actual_entries += 1
                    actual_bytes += path.stat().st_size

        # ---------------------------------------------------------
        # 3. Mostrar comparación
        # ---------------------------------------------------------

        print()
        print("EXPECTED")
        print("--------")
        print(f"Entries   : {expected_entries}")
        print(f"Dirs      : {expected_dirs}")
        print(f"Files     : {expected_files}")
        print(f"Symlinks  : {expected_symlinks}")
        print(f"Bytes     : {expected_bytes:,}")

        print()
        print("ACTUAL")
        print("------")
        print(f"Entries   : {actual_entries}")
        print(f"Dirs      : {actual_dirs}")
        print(f"Files     : {actual_files}")
        print(f"Symlinks  : {actual_symlinks}")
        print(f"Bytes     : {actual_bytes:,}")

        # ---------------------------------------------------------
        # 4. Validaciones
        # ---------------------------------------------------------

        errors = []

        if expected_entries != actual_entries:
            errors.append(
                f"Cantidad de entradas incorrecta: "
                f"esperadas={expected_entries}, "
                f"actuales={actual_entries}"
            )

        if expected_dirs != actual_dirs:
            errors.append(
                f"Cantidad de directorios incorrecta: "
                f"esperados={expected_dirs}, "
                f"actuales={actual_dirs}"
            )

        if expected_files != actual_files:
            errors.append(
                f"Cantidad de archivos incorrecta: "
                f"esperados={expected_files}, "
                f"actuales={actual_files}"
            )

        if expected_symlinks != actual_symlinks:
            errors.append(
                f"Cantidad de symlinks incorrecta: "
                f"esperados={expected_symlinks}, "
                f"actuales={actual_symlinks}"
            )

        if expected_bytes != actual_bytes:
            errors.append(
                f"Tamaño total incorrecto: "
                f"esperado={expected_bytes:,}, "
                f"actual={actual_bytes:,}"
            )

        if errors:
            print()
            print("VALIDATION FAILED")
            print("-----------------")

            for error in errors:
                print(f"- {error}")

            raise RuntimeError(
                "La validación de la migración WEB falló."
            )

        print()
        print("WEB VALIDATION: OK")

    def migrate(
        self,
        destination: Path,
        dry_run: bool = True,
    ) -> int:
        """
        Copia el web root del backup hacia destination.

        En dry_run=True no modifica el filesystem.

        Devuelve la cantidad de entradas procesadas.
        """

        destination = destination.resolve()
        prefix = f"{self.web_root}/"

        created_paths: list[Path] = []

        processed = 0
        files = 0
        directories = 0
        symlinks = 0
        skipped = 0
        bytes_total = 0

        if not dry_run:
            user_uid, user_gid = self._get_hestia_ids()
            www_data_gid = self._get_www_data_gid()
        else:
            user_uid = None
            user_gid = None
            www_data_gid = None

        process, tar = self._tar_listing()

        try:
            for member in tar:
                if not (
                    member.name == self.web_root
                    or member.name.startswith(prefix)
                ):
                    continue

                # -------------------------------------------------
                # Ruta relativa dentro del web root
                # -------------------------------------------------

                if member.name == self.web_root:
                    relative_path = Path()
                else:
                    relative_path = Path(
                        member.name[len(prefix):]
                    )

                if relative_path == Path():
                    target = destination
                else:
                    target = destination / relative_path

                # -------------------------------------------------
                # Protección contra path traversal
                # -------------------------------------------------

                target_resolved = target.resolve()

                try:
                    target_resolved.relative_to(destination)
                except ValueError as exc:
                    raise RuntimeError(
                        "Ruta insegura detectada en el backup: "
                        f"{member.name}"
                    ) from exc

                processed += 1

                # -------------------------------------------------
                # DRY RUN
                # -------------------------------------------------

                if dry_run:

                    if member.isdir():
                        directories += 1

                    elif member.isfile():
                        files += 1
                        bytes_total += member.size

                    elif member.issym():
                        symlinks += 1

                    else:
                        skipped += 1

                    continue

                # -------------------------------------------------
                # Directorios
                # -------------------------------------------------

                if member.isdir():
                    directories += 1

                    existed = target.exists()

                    target.mkdir(
                        parents=True,
                        exist_ok=True,
                    )

                    if not existed:
                        created_paths.append(target)

                    # public_html es una estructura propia de Hestia.
                    # No conservamos su permiso del backup de Plesk.
                    if relative_path == Path():
                        os.chmod(target, 0o751)
                        os.chown(
                            target,
                            user_uid,
                            www_data_gid,
                        )
                    else:
                        os.chmod(
                            target,
                            member.mode & 0o7777,
                        )
                        os.chown(
                            target,
                            user_uid,
                            user_gid,
                        )

                    os.utime(
                        target,
                        (member.mtime, member.mtime),
                        follow_symlinks=False,
                    )

                # -------------------------------------------------
                # Archivos
                # -------------------------------------------------

                elif member.isfile():
                    files += 1
                    bytes_total += member.size

                    existed = target.exists()

                    target.parent.mkdir(
                        parents=True,
                        exist_ok=True,
                    )

                    source = tar.extractfile(member)

                    if source is None:
                        raise RuntimeError(
                            "No se pudo leer el archivo "
                            f"del TAR: {member.name}"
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

                    os.utime(
                        target,
                        (member.mtime, member.mtime),
                    )

                    os.chown(
                        target,
                        user_uid,
                        user_gid,
                    )

                    if not existed:
                        created_paths.append(target)

                # -------------------------------------------------
                # Symlinks
                # -------------------------------------------------

                elif member.issym():
                    symlinks += 1

                    target.parent.mkdir(
                        parents=True,
                        exist_ok=True,
                    )

                    existed = target.exists() or target.is_symlink()

                    if existed:
                        target.unlink()

                    os.symlink(
                        member.linkname,
                        target,
                    )

                    os.lchown(
                        target,
                        user_uid,
                        user_gid,
                    )

                    if not existed:
                        created_paths.append(target)

                # -------------------------------------------------
                # Otros tipos
                # -------------------------------------------------

                else:
                    skipped += 1

        finally:
            tar.close()

            if process.stdout is not None:
                process.stdout.close()

            returncode = process.wait()

            if returncode != 0 and returncode != -13:
                raise RuntimeError(
                    f"zstd terminó con código {returncode}."
                )

        print()
        print("WebMigration")
        print("----------------------------------------")
        print(
            f"Modo       : "
            f"{'DRY-RUN' if dry_run else 'MIGRACIÓN'}"
        )
        print(f"Web root   : {self.web_root}")
        print(f"Directorios: {directories}")
        print(f"Archivos   : {files}")
        print(f"Symlinks   : {symlinks}")
        print(f"Otros      : {skipped}")
        print(f"Entradas   : {processed}")
        print(f"Bytes      : {bytes_total:,}")
        print("----------------------------------------")

        if not dry_run:
            try:
                self.validate(destination)
            except Exception:
                print()
                print("WEB MIGRATION FAILED")
                print("---------------------")
                print("Iniciando rollback...")

                self.rollback(created_paths)

                raise

    def rollback(self, created_paths: list[Path]) -> None:
        """
        Elimina únicamente los elementos creados durante la migración WEB.
        """

        print()
        print("WEB ROLLBACK")
        print("------------")

        removed_files = 0
        removed_dirs = 0
        failed = 0

        # Primero archivos/symlinks y después directorios.
        for path in reversed(created_paths):
            path = Path(path)

            try:
                if path.is_symlink():
                    path.unlink()
                    removed_files += 1

                elif path.is_file():
                    path.unlink()
                    removed_files += 1

                elif path.is_dir():
                    path.rmdir()
                    removed_dirs += 1

            except FileNotFoundError:
                continue

            except OSError as exc:
                failed += 1
                print(f"ERROR eliminando {path}: {exc}")

        print()
        print(f"Files/Symlinks removed : {removed_files}")
        print(f"Directories removed    : {removed_dirs}")
        print(f"Errors                 : {failed}")

        if failed:
            raise RuntimeError(
                "El rollback WEB terminó con errores."
            )

        print("WEB ROLLBACK: OK")
