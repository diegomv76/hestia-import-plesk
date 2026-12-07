from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import secrets
import string
import subprocess
import tarfile

from hestia_import_plesk.hestia.client import HestiaClient
from hestia_import_plesk.plesk.parser import (
    DatabaseInfo,
    DatabaseUserInfo,
    DomainInfo,
)


@dataclass
class DatabaseBackupInfo:
    database: str
    db_type: str
    version: str | None
    charset: str | None
    collation: str | None
    server_host: str | None
    server_port: int | None
    archive: Path
    sql_size: int
    compressed_size: int
    archive_format: str


@dataclass
class DatabaseUserPlan:
    source_name: str
    destination_name: str
    role: str | None
    allowed_host: str
    password: str
    primary: bool


@dataclass
class DatabasePlan:
    domain: str
    hestia_user: str

    source_database: str
    destination_database: str

    db_type: str
    version: str | None
    charset: str | None
    collation: str | None

    archive: Path

    primary_user: DatabaseUserPlan
    secondary_users: list[DatabaseUserPlan]


class DatabaseMigration:
    """
    Migración de bases de datos desde un backup Plesk hacia Hestia.

    Flujo:

        Plesk XML
            ↓
        DomainInfo
            ↓
        DatabaseInfo + DatabaseUserInfo
            ↓
        DatabaseMigration
            ↓
        inspect()
            ↓
        plan()
            ↓
        dry_run()
            ↓
        migrate()
            ↓
        validate()

    El executor real se habilitará después de validar
    completamente el plan.
    """

    def __init__(
        self,
        backup_domain_path: Path,
        domain: DomainInfo,
        hestia_user: str,
        hestia_client: HestiaClient | None = None,
        primary_user: str | None = None,
    ) -> None:

        self.backup_domain_path = backup_domain_path.resolve()
        self.domain = domain
        self.hestia_user = hestia_user
        self.hestia_client = hestia_client
        self.primary_user = primary_user

        self.created_database = False
        self.created_database_users: list[tuple[str, str]] = []

    def _extract_sql(
        self,
        archive: Path,
        destination: Path,
    ) -> Path:
        """Extract the single SQL file contained in a Plesk dump archive."""

        destination = destination.resolve()

        destination.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        command = [
            "zstd",
            "-dc",
            str(archive),
        ]

        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        assert process.stdout is not None
        assert process.stderr is not None

        extracted_count = 0

        try:
            with tarfile.open(
                fileobj=process.stdout,
                mode="r|",
            ) as tar:

                for member in tar:

                    if not member.isfile():
                        continue

                    extracted_count += 1

                    if extracted_count > 1:
                        raise RuntimeError(
                            f"Se esperaba exactamente un archivo SQL "
                            f"en {archive}, pero se encontraron "
                            f"múltiples archivos"
                        )

                    extracted = tar.extractfile(member)

                    if extracted is None:
                        raise RuntimeError(
                            f"No se pudo extraer {member.name} "
                            f"desde {archive}"
                        )

                    with destination.open("wb") as output:
                        while True:
                            chunk = extracted.read(1024 * 1024)

                            if not chunk:
                                break

                            output.write(chunk)

            if extracted_count != 1:
                raise RuntimeError(
                    f"Se esperaba exactamente un archivo SQL "
                    f"en {archive}, pero se encontraron "
                    f"{extracted_count}"
                )

        finally:
            stderr = process.stderr.read().decode(
                "utf-8",
                errors="replace",
            )

            return_code = process.wait()

            if return_code != 0:
                raise RuntimeError(
                    f"zstd falló con código {return_code}: "
                    f"{stderr.strip()}"
                )

        return destination

    def _temporary_sql_path(
        self,
        plan: DatabasePlan,
    ) -> Path:
        """Return a temporary SQL path for this database migration."""

        safe_domain = self.domain.name.replace("/", "_")
        safe_database = plan.destination_database.replace("/", "_")

        return Path("/tmp") / (
            f"hestia-import-plesk-"
            f"{self.hestia_user}-"
            f"{safe_domain}-"
            f"{safe_database}.sql"
        )

    def _validate_created_database(
        self,
        plan: DatabasePlan,
    ) -> None:
        """Validate the database and all planned users."""

        if self.hestia_client is None:
            raise RuntimeError(
                "HestiaClient es requerido para validar "
                "la migración"
            )

        database = self._destination_database_name(plan)

        if not self.hestia_client.database_exists(database):
            raise RuntimeError(
                f"La base de datos {database} "
                f"no existe después de crearla"
            )

        users = [plan.primary_user] + plan.secondary_users

        for user_plan in users:

            username = (
                f"{self.hestia_user}_"
                f"{user_plan.destination_name}"
            )

            if not self.hestia_client.database_user_exists(
                username,
                user_plan.allowed_host,
            ):
                raise RuntimeError(
                    f"El usuario {username}@"
                    f"{user_plan.allowed_host} "
                    f"no existe"
                )

            grants = self.hestia_client.database_user_grants(
                username,
                user_plan.allowed_host,
                database,
            )

            if not grants:
                raise RuntimeError(
                    f"El usuario {username}@"
                    f"{user_plan.allowed_host} "
                    f"no tiene permisos sobre "
                    f"{database}"
                )

    def _destination_database_name(
        self,
        plan: DatabasePlan,
    ) -> str:
        """Return the actual MariaDB database name created by Hestia."""

        return (
            f"{self.hestia_user}_"
            f"{plan.destination_database}"
        )

    def _preflight(
        self,
        plan: DatabasePlan,
    ) -> None:
        """Validate that the destination is safe to create."""

        if self.hestia_client is None:
            raise RuntimeError(
                "HestiaClient es requerido para ejecutar "
                "el pre-flight"
            )

        database = self._destination_database_name(plan)

        print()
        print("PRE-FLIGHT")
        print("----------")

        # ---------------------------------------------------------
        # 1. DATABASE
        # ---------------------------------------------------------

        if self.hestia_client.database_exists(database):
            raise RuntimeError(
                f"ABORTADO: la base de datos "
                f"{database} ya existe en Hestia."
            )

        print(
            f"Database {database}: available"
        )

        # ---------------------------------------------------------
        # 2. USERS
        # ---------------------------------------------------------

        users = [
            plan.primary_user,
            *plan.secondary_users,
        ]

        for user_plan in users:

            username = (
                f"{self.hestia_user}_"
                f"{user_plan.destination_name}"
            )

            host = user_plan.allowed_host

            if self.hestia_client.database_user_exists(
                username,
                host,
            ):
                raise RuntimeError(
                    f"ABORTADO: el usuario "
                    f"{username}@{host} "
                    f"ya existe en Hestia/MariaDB."
                )

            print(
                f"User {username}@{host}: available"
            )

        print("Pre-flight: OK")

    # ------------------------------------------------------------------
    # BACKUP
    # ------------------------------------------------------------------

    def _find_archive(
        self,
        database: DatabaseInfo,
    ) -> Path:
        """
        Resuelve el archivo backup_sqldump_*.tzst correspondiente
        a una base.
        """

        if not database.dump_path:
            raise ValueError(
                f"La base {database.name} no tiene dump_path."
            )

        dump_dir = (
            self.backup_domain_path
            / database.dump_path.strip("/")
        )

        if not dump_dir.is_dir():
            raise FileNotFoundError(
                f"No existe el directorio del dump: {dump_dir}"
            )

        candidates = sorted(
            dump_dir.glob("backup_sqldump_*.tzst")
        )

        if not candidates:
            raise FileNotFoundError(
                "No se encontró backup_sqldump_*.tzst en "
                f"{dump_dir}"
            )

        if len(candidates) > 1:
            candidates.sort(
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )

        return candidates[0]

    def _open_tar_stream(
        self,
        archive: Path,
    ):
        """
        Abre:

            .tzst → zstd → TAR

        en modo streaming.
        """

        process = subprocess.Popen(
            [
                "zstd",
                "-dc",
                str(archive),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        if process.stdout is None:
            process.kill()

            raise RuntimeError(
                "No se pudo abrir stdout de zstd."
            )

        tar = tarfile.open(
            fileobj=process.stdout,
            mode="r|",
        )

        return process, tar

    def _get_sql_size(
        self,
        archive: Path,
    ) -> int:
        """
        Obtiene el tamaño del SQL dentro del TAR sin extraerlo.
        """

        process, tar = self._open_tar_stream(archive)

        try:
            sql_members = []

            for member in tar:

                if member.isfile():
                    sql_members.append(member)

            if not sql_members:
                raise RuntimeError(
                    f"No se encontró ningún archivo SQL "
                    f"dentro de {archive}"
                )

            if len(sql_members) > 1:
                raise RuntimeError(
                    f"Se encontraron múltiples archivos "
                    f"dentro de {archive}: "
                    f"{len(sql_members)}"
                )

            return sql_members[0].size

        finally:
            tar.close()

            if process.stdout is not None:
                process.stdout.close()

            process.wait()

    def inspect_database(
        self,
        database: DatabaseInfo,
    ) -> DatabaseBackupInfo:
        """
        Inspecciona una base sin modificar nada.
        """

        archive = self._find_archive(database)

        if not archive.is_file():
            raise FileNotFoundError(
                f"No existe el backup: {archive}"
            )

        compressed_size = archive.stat().st_size

        sql_size = self._get_sql_size(archive)

        return DatabaseBackupInfo(
            database=database.name,
            db_type=database.db_type,
            version=database.version,
            charset=database.charset,
            collation=database.collation,
            server_host=database.server_host,
            server_port=database.server_port,
            archive=archive,
            sql_size=sql_size,
            compressed_size=compressed_size,
            archive_format="zstd -> tar -> sql",
        )

    # ------------------------------------------------------------------
    # PASSWORD
    # ------------------------------------------------------------------

    @staticmethod
    def _generate_password(
        length: int = 24,
    ) -> str:
        """
        Genera una contraseña segura para MariaDB.

        No incluye comillas simples, comillas dobles ni backslash
        para simplificar su uso posterior en SQL.
        """

        alphabet = (
            string.ascii_letters
            + string.digits
            + "!@#$%^&*()-_=+"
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
                and any(
                    c in "!@#$%^&*()-_=+"
                    for c in password
                )
            ):
                return password

    # ------------------------------------------------------------------
    # USERS
    # ------------------------------------------------------------------

    def _select_primary_user(
        self,
    ) -> DatabaseUserInfo:
        """
        Determina el usuario principal.

        Prioridad:

        1. primary_user explícito.
        2. usuario marcado default=True.
        3. Si hay exactamente un usuario, ese usuario.
        4. Si hay múltiples usuarios sin default, falla.

        Esto evita elegir arbitrariamente un usuario.
        """

        users = self.domain.database_users

        if not users:
            raise ValueError(
                f"La base {self.domain.name} no tiene "
                "usuarios de base de datos."
            )

        if self.primary_user:

            for user in users:

                if user.name == self.primary_user:
                    return user

            raise ValueError(
                f"El usuario DB indicado como principal "
                f"no existe: {self.primary_user}"
            )

        default_users = [
            user
            for user in users
            if user.default
        ]

        if len(default_users) == 1:
            return default_users[0]

        if len(default_users) > 1:
            raise ValueError(
                "Hay múltiples usuarios DB marcados "
                "como default=True."
            )

        if len(users) == 1:
            return users[0]

        user_names = ", ".join(user.name for user in users)

        raise ValueError(
            f"La base {self.domain.name} tiene "
            f"{len(users)} usuarios DB y ninguno está "
            "marcado como default=True. "
            f"Usuarios disponibles: {user_names}. "
            "Debe indicarse primary_user explícitamente."
        )

    # ------------------------------------------------------------------
    # PLAN
    # ------------------------------------------------------------------

    def plan(
        self,
        database: DatabaseInfo,
    ) -> tuple[DatabasePlan, DatabaseBackupInfo]:
        """
        Genera el plan completo de migración.

        No modifica Hestia.
        """

        backup_info = self.inspect_database(
            database
        )

        primary_source = self._select_primary_user()

        primary_plan = DatabaseUserPlan(
            source_name=primary_source.name,
            destination_name=primary_source.name,
            role=primary_source.role,
            allowed_host="localhost",
            password=self._generate_password(),
            primary=True,
        )

        secondary_users: list[DatabaseUserPlan] = []

        for source_user in self.domain.database_users:

            if source_user.name == primary_source.name:
                continue

            secondary_users.append(
                DatabaseUserPlan(
                    source_name=source_user.name,
                    destination_name=source_user.name,
                    role=source_user.role,
                    allowed_host=(
                        source_user.allowed_host
                        or "%"
                    ),
                    password=self._generate_password(),
                    primary=False,
                )
            )

        return (
            DatabasePlan(
                domain=self.domain.name,
                hestia_user=self.hestia_user,
                source_database=database.name,
                destination_database=database.name,
                db_type=database.db_type,
                version=database.version,
                charset=database.charset,
                collation=database.collation,
                archive=backup_info.archive,
                primary_user=primary_plan,
                secondary_users=secondary_users,
            ),
            backup_info,
        )

    # ------------------------------------------------------------------
    # PRE-FLIGHT
    # ------------------------------------------------------------------

    def preflight(
        self,
        database: DatabaseInfo,
    ) -> DatabasePlan:
        """
        Genera el plan y ejecuta solamente el pre-flight.

        No crea bases, usuarios ni importa datos.
        """

        plan, _ = self.plan(database)

        self._preflight(plan)

        return plan

    # ------------------------------------------------------------------
    # DRY RUN
    # ------------------------------------------------------------------

    def dry_run(
        self,
        plan: DatabasePlan,
        backup_info: DatabaseBackupInfo,
    ) -> DatabasePlan:
        """
        Muestra un resumen de la migración sin modificar Hestia.
        """

        destination_database = (
            f"{self.hestia_user}_"
            f"{plan.destination_database}"
        )

        primary_username = (
            f"{self.hestia_user}_"
            f"{plan.primary_user.destination_name}"
        )

        print()
        print("DatabaseMigration")
        print("----------------------------------------")
        print("Modo           : DRY-RUN")
        print(f"Dominio        : {plan.domain}")
        print(f"Hestia user    : {plan.hestia_user}")
        print()

        print("DATABASE BACKUP")
        print("----------------")
        print(f"Database       : {plan.source_database}")
        print(f"Type           : {plan.db_type}")
        print(f"Version        : {plan.version or '-'}")
        print(f"Charset        : {plan.charset or '-'}")
        print(f"Collation      : {plan.collation or '-'}")
        print(
            f"Server         : "
            f"{backup_info.server_host or '-'}:"
            f"{backup_info.server_port or '-'}"
        )
        print(f"Archive        : {plan.archive}")
        print(
            f"Compressed     : "
            f"{self._format_size(backup_info.compressed_size)}"
        )
        print(
            f"SQL size       : "
            f"{self._format_size(backup_info.sql_size)}"
        )
        print(f"Format         : {backup_info.archive_format}")
        print()

        print("DATABASE DESTINATION")
        print("--------------------")
        print(f"Database       : {destination_database}")
        print(f"Primary user   : {primary_username}")
        print(
            f"Secondary users: "
            f"{len(plan.secondary_users)}"
        )
        print()

        print(
            "DRY-RUN: no se realizaron cambios "
            "en Hestia."
        )

        return plan

    # ------------------------------------------------------------------
    # ROLLBACK
    # ------------------------------------------------------------------

    def _rollback(
        self,
        plan: DatabasePlan,
    ) -> None:
        """
        Elimina únicamente los objetos creados
        por esta ejecución de la migración.
        """

        if self.hestia_client is None:
            return

        database = self._destination_database_name(plan)

        print()
        print("ROLLBACK")
        print("----------------------------------------")

        # --------------------------------------------------
        # 1. ELIMINAR USUARIOS SECUNDARIOS
        # --------------------------------------------------
        #
        # Estos usuarios fueron creados directamente
        # mediante CREATE USER en MariaDB.
        #
        for username, host in reversed(
            self.created_database_users
        ):
            print(
                f"Eliminando usuario: "
                f"{username}@{host}"
            )

            try:
                self.hestia_client.execute_mariadb(
                    "DROP USER IF EXISTS "
                    f"{self.hestia_client._quote_mysql_string(username)}@"
                    f"{self.hestia_client._quote_mysql_string(host)}"
                )
            except Exception as exc:
                print(
                    f"ERROR eliminando "
                    f"{username}@{host}: {exc}"
                )

        self.created_database_users.clear()

        # --------------------------------------------------
        # 2. ELIMINAR BASE + USUARIO PRINCIPAL
        # --------------------------------------------------
        #
        # La base principal fue creada mediante
        # v-add-database, por lo que debe eliminarse
        # mediante v-delete-database.
        #
        if self.created_database:
            print(
                f"Eliminando base de datos Hestia: "
                f"{database}"
            )

            try:
                self.hestia_client.delete_database(
                    self.hestia_user,
                    database,
                )
            except Exception as exc:
                print(
                    f"ERROR eliminando "
                    f"{database}: {exc}"
                )

            self.created_database = False

    # ------------------------------------------------------------------
    # MIGRATION
    # ------------------------------------------------------------------

    def migrate(
        self,
        database: DatabaseInfo,
        dry_run: bool = True,
    ) -> None:
        """Execute the database migration."""

        plan, backup_info = self.plan(database)

        if dry_run:
            self.dry_run(plan, backup_info)
            return

        if self.hestia_client is None:
            raise RuntimeError(
                "HestiaClient es requerido para ejecutar "
                "la migración"
            )

        database = self._destination_database_name(plan)

        print()
        print("DATABASE MIGRATION")
        print("==================")
        print(f"Domain:       {plan.domain}")
        print(f"Hestia user:  {plan.hestia_user}")
        print(f"Database:     {database}")

        # ---------------------------------------------------------
        # SAFETY CHECKS
        # ---------------------------------------------------------

        self._preflight(plan)

        if self.hestia_client.database_exists(database):
            raise RuntimeError(
                f"ABORTADO: la base de datos "
                f"{database} ya existe en Hestia."
            )

        print("1. Database does not exist: OK")

        sql_path: Path | None = None

        try:

            # ---------------------------------------------------------
            # 2. CREATE DATABASE + PRIMARY USER
            # ---------------------------------------------------------

            primary = plan.primary_user

            primary_username = (
                f"{self.hestia_user}_"
                f"{primary.destination_name}"
            )

            print()
            print("2. Creating database...")
            print(f"   Database: {database}")
            print(f"   User:     {primary_username}")

            self.hestia_client.add_database(
                user=self.hestia_user,
                database=plan.destination_database,
                db_user=primary.destination_name,
                db_password=primary.password,
                db_type=plan.db_type,
                host="localhost",
                charset=plan.charset or "UTF8",
            )

            self.created_database = True


            # ---------------------------------------------------------
            # 3. VERIFY DATABASE
            # ---------------------------------------------------------

            if not self.hestia_client.database_exists(database):
                raise RuntimeError(
                    f"La base de datos {database} "
                    f"no fue creada correctamente"
                )

            print("   Database created: OK")

            # ---------------------------------------------------------
            # 4. CREATE SECONDARY USERS
            # ---------------------------------------------------------

            if plan.secondary_users:
                print()
                print("3. Creating secondary users...")

                for user_plan in plan.secondary_users:

                    username = (
                        f"{self.hestia_user}_"
                        f"{user_plan.destination_name}"
                    )

                    print(
                        f"   Creating {username}@"
                        f"{user_plan.allowed_host}"
                    )

                    if self.hestia_client.database_user_exists(
                        username,
                        user_plan.allowed_host,
                    ):
                        raise RuntimeError(
                            f"El usuario {username}@"
                            f"{user_plan.allowed_host} "
                            f"ya existe"
                        )

                    self.hestia_client.create_database_user(
                        username=username,
                        password=user_plan.password,
                        host=user_plan.allowed_host,
                    )

                    self.created_database_users.append(
                        (
                            username,
                            user_plan.allowed_host,
                        )
                    )

                    self.hestia_client.grant_database_privileges(
                        username=username,
                        database=database,
                        host=user_plan.allowed_host,
                    )

            else:
                print()
                print("3. No secondary users")

            # ---------------------------------------------------------
            # 5. VERIFY USERS AND GRANTS
            # ---------------------------------------------------------

            print()
            print("4. Validating users and grants...")

            self._validate_created_database(plan)

            print("   Users and grants: OK")

            # ---------------------------------------------------------
            # 6. EXTRACT SQL
            # ---------------------------------------------------------

            sql_path = self._temporary_sql_path(plan)

            print()
            print("5. Extracting SQL dump...")
            print(f"   {sql_path}")

            self._extract_sql(
                plan.archive,
                sql_path,
            )

            # ---------------------------------------------------------
            # 7. IMPORT
            # ---------------------------------------------------------

            print()
            print("6. Importing database...")

            self.hestia_client.import_database(
                user=self.hestia_user,
                database=plan.destination_database,
                dump_path=sql_path,
            )

            print("   Import completed: OK")

            # ---------------------------------------------------------
            # 8. FINAL VALIDATION
            # ---------------------------------------------------------

            self.validate(plan)

            print()
            print("DATABASE MIGRATION COMPLETED")
            print("=============================")

        except Exception as exc:

            print()
            print("DATABASE MIGRATION FAILED")
            print("==========================")
            print(f"Error: {exc}")

            # -----------------------------------------------------
            # AUTOMATIC ROLLBACK
            # -----------------------------------------------------

            self._rollback(plan)

            # Re-lanzamos el error original.
            raise

        finally:

            # ---------------------------------------------------------
            # TEMPORARY SQL CLEANUP
            # ---------------------------------------------------------

            if sql_path is not None and sql_path.exists():

                try:
                    sql_path.unlink()

                    print()
                    print(
                        "Temporary SQL removed:"
                        f" {sql_path}"
                    )

                except Exception as cleanup_error:

                    print(
                        "WARNING: no se pudo eliminar "
                        f"el SQL temporal {sql_path}: "
                        f"{cleanup_error}"
                    )

    # ------------------------------------------------------------------
    # VALIDATION
    # ------------------------------------------------------------------

    def validate(
        self,
        plan: DatabasePlan,
    ) -> None:
        """
        Validación posterior a la migración.

        Comprueba:
        - existencia de la base de datos;
        - existencia de los usuarios;
        - permisos sobre la base;
        - existencia de tablas.
        """

        if self.hestia_client is None:
            raise RuntimeError(
                "Se necesita HestiaClient para validar "
                "la migración."
            )

        database = self._destination_database_name(plan)

        print()
        print("VALIDATION")
        print("----------")
        print(f"Database: {database}")

        # --------------------------------------------------
        # 1. DATABASE + USERS + GRANTS
        # --------------------------------------------------

        self._validate_created_database(plan)

        print("Database exists: OK")
        print("Users and grants: OK")

        # --------------------------------------------------
        # 2. TABLES
        # --------------------------------------------------

        table_count = self.hestia_client.database_table_count(
            database
        )

        print(
            f"Tables: {table_count}"
        )

        if table_count == 0:
            raise RuntimeError(
                f"La base de datos {database} "
                f"no contiene tablas después de la migración."
            )

        print("Validation: OK")

    # ------------------------------------------------------------------
    # UTILITIES
    # ------------------------------------------------------------------

    @staticmethod
    def _format_size(
        size: int,
    ) -> str:
        """
        Convierte bytes a formato legible.
        """

        value = float(size)

        units = [
            "B",
            "KiB",
            "MiB",
            "GiB",
            "TiB",
        ]

        for unit in units:

            if value < 1024:
                return f"{value:.2f} {unit}"

            value /= 1024

        return f"{value:.2f} PiB"
