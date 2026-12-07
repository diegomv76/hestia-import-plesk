from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

HESTIA_BIN = "/usr/local/hestia/bin"


@dataclass
class HestiaDnsRecord:
    id: int
    name: str
    record_type: str
    value: str
    priority: str | None = None
    date: str | None = None
    ttl: int | None = None
    suspended: str | None = None


@dataclass
class HestiaDatabase:
    name: str
    database: str
    db_user: str
    host: str
    db_type: str
    charset: str | None = None
    disk: int | None = None
    suspended: str | None = None


class HestiaClient:
    """
    Cliente para ejecutar comandos de HestiaCP.
    """

    def __init__(
        self,
        bin_path: str = HESTIA_BIN,
        use_sudo: bool = False,
    ) -> None:
        self.bin_path = bin_path
        self.use_sudo = use_sudo

    def _command(
        self,
        command: str,
    ) -> str:
        return f"{self.bin_path}/{command}"

    def _run(
        self,
        command: list[str],
    ) -> str:

        if self.use_sudo:
            command = ["sudo", *command]

        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
        )

        if result.returncode != 0:
            raise RuntimeError(
                f"Comando Hestia falló ({result.returncode}):\n"
                f"{' '.join(command)}\n\n"
                f"STDOUT:\n{result.stdout}\n\n"
                f"STDERR:\n{result.stderr}"
            )

        return result.stdout

    # ------------------------------------------------------------------
    # DNS
    # ------------------------------------------------------------------

    def list_dns_records(
        self,
        user: str,
        domain: str,
    ) -> list[HestiaDnsRecord]:
        """
        Obtiene los registros DNS existentes en Hestia
        utilizando el formato JSON de v-list-dns-records.
        """

        output = self._run(
            [
                self._command("v-list-dns-records"),
                user,
                domain,
                "json",
            ]
        )

        data = json.loads(output)

        records: list[HestiaDnsRecord] = []

        for item in data.values():
            records.append(
                HestiaDnsRecord(
                    id=int(item["ID"]),
                    name=item["RECORD"],
                    record_type=item["TYPE"],
                    value=item["VALUE"],
                    priority=item.get("PRIORITY") or None,
                    date=item.get("DATE") or None,
                    ttl=(
                        int(item["TTL"])
                        if item.get("TTL")
                        else None
                    ),
                    suspended=item.get("SUSPENDED") or None,
                )
            )

        return records

    def add_dns_record(
        self,
        user: str,
        domain: str,
        record: str,
        record_type: str,
        value: str,
        priority: str | None = None,
        ttl: str | None = None,
    ) -> str:
        """
        Agrega un registro DNS mediante v-add-dns-record.
        """

        command = [
            self._command("v-add-dns-record"),
            user,
            domain,
            record,
            record_type,
            value,
        ]

        if priority is not None:
            command.append(priority)

        if ttl is not None:
            command.extend(
                [
                    "",
                    "",
                    ttl,
                ]
            )

        return self._run(command)

    def delete_dns_record(
        self,
        user: str,
        domain: str,
        record_id: int,
    ) -> str:
        """
        Elimina un registro DNS mediante v-delete-dns-record.
        """

        return self._run(
            [
                self._command("v-delete-dns-record"),
                user,
                domain,
                str(record_id),
            ]
        )

    # ------------------------------------------------------------------
    # DATABASES
    # ------------------------------------------------------------------

    def list_databases(
        self,
        user: str,
    ) -> list[HestiaDatabase]:
        """
        Obtiene las bases de datos del usuario Hestia.

        Utiliza:

            v-list-databases USER json
        """

        output = self._run(
            [
                self._command("v-list-databases"),
                user,
                "json",
            ]
        )

        data = json.loads(output)

        databases: list[HestiaDatabase] = []

        for item in data.values():

            databases.append(
                HestiaDatabase(
                    name=item.get("DATABASE", ""),
                    database=item.get("DATABASE", ""),
                    db_user=item.get("DBUSER", ""),
                    host=item.get("HOST", ""),
                    db_type=item.get("TYPE", ""),
                    charset=item.get("CHARSET") or None,
                    disk=(
                        int(item["U_DISK"])
                        if item.get("U_DISK")
                        else None
                    ),
                    suspended=item.get("SUSPENDED") or None,
                )
            )

        return databases

    def add_database(
        self,
        user: str,
        database: str,
        db_user: str,
        db_password: str,
        db_type: str = "mysql",
        host: str = "localhost",
        charset: str = "UTF8",
    ) -> str:
        """
        Crea una base de datos y su usuario en Hestia.

        Hestia agrega automáticamente el prefijo del usuario.

        Ejemplo:

            user = estudiorsi
            database = proar_st
            db_user = proar_wp

        puede generar:

            estudiorsi_proar_st
            estudiorsi_proar_wp
        """

        return self._run(
            [
                self._command("v-add-database"),
                user,
                database,
                db_user,
                db_password,
                db_type,
                host,
                charset,
            ]
        )

    def import_database(
        self,
        user: str,
        database: str,
        dump_path: Path | str,
    ) -> str:
        """
        Importa un dump SQL existente en una base Hestia.

        Utiliza:

            v-import-database USER DATABASE PATH

        El PATH debe apuntar a un archivo real.
        """

        dump_path = Path(dump_path).resolve()

        if not dump_path.is_file():
            raise FileNotFoundError(
                f"No existe el dump SQL: {dump_path}"
            )

        hestia_database = f"{user}_{database}"

        return self._run(
            [
                self._command("v-import-database"),
                user,
                hestia_database,
                str(dump_path),
            ]
        )

    def delete_database(
        self,
        user: str,
        database: str,
    ) -> str:
        """
        Elimina una base de datos de Hestia.
        """

        return self._run(
            [
                self._command("v-delete-database"),
                user,
                database,
            ]
        )

    # ------------------------------------------------------------------
    # WEB DOMAINS
    # ------------------------------------------------------------------

    def web_domain_exists(
        self,
        user: str,
        domain: str,
    ) -> bool:
        """Return True if the web domain exists for the Hestia user."""

        result = subprocess.run(
            [
                self._command("v-list-web-domain"),
                user,
                domain,
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        return result.returncode == 0

    def add_web_domain(
        self,
        user: str,
        domain: str,
    ) -> str:
        """Create a web domain in Hestia."""

        return self._run(
            [
                self._command("v-add-web-domain"),
                user,
                domain,
            ]
        )

    def delete_web_domain(
        self,
        user: str,
        domain: str,
    ) -> str:
        """Delete a web domain from Hestia."""

        return self._run(
            [
                self._command("v-delete-web-domain"),
                user,
                domain,
            ]
        )

    # ------------------------------------------------------------------
    # MAIL
    # ------------------------------------------------------------------

    def mail_domain_exists(
        self,
        user: str,
        domain: str,
    ) -> bool:
        """
        Verifica si existe un dominio de correo en Hestia.
        """

        result = subprocess.run(
            [
                self._command("v-list-mail-domain"),
                user,
                domain,
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        return result.returncode == 0

    def add_mail_domain(
        self,
        user: str,
        domain: str,
    ) -> None:
        """
        Crea un dominio de correo en Hestia.
        """

        self._run(
            [
                self._command("v-add-mail-domain"),
                user,
                domain,
            ]
        )

    def delete_mail_domain(
        self,
        user: str,
        domain: str,
    ) -> None:
        """
        Elimina un dominio de correo de Hestia.
        """

        self._run(
            [
                self._command("v-delete-mail-domain"),
                user,
                domain,
            ]
        )

    def list_mail_accounts(
        self,
        user: str,
        domain: str,
    ) -> dict:
        """
        Obtiene las cuentas de correo de un dominio Hestia.

        Utiliza:

            v-list-mail-accounts USER DOMAIN json

        Devuelve un diccionario cuyas claves son los nombres
        de las cuentas.
        """

        output = self._run(
            [
                self._command("v-list-mail-accounts"),
                user,
                domain,
                "json",
            ]
        )

        if not output.strip():
            return {}

        return json.loads(output)

    def delete_mail_account(
        self,
        user: str,
        domain: str,
        mailbox: str,
    ) -> None:
        """
        Elimina una cuenta de correo de Hestia.
        """

        self._run(
            [
                self._command("v-delete-mail-account"),
                user,
                domain,
                mailbox,
            ]
        )

    # ------------------------------------------------------------------
    # MYSQL / MARIADB
    # ------------------------------------------------------------------

    def execute_mariadb(
        self,
        sql: str,
    ) -> str:
        """
        Ejecuta SQL administrativo mediante MariaDB local.

        Se utiliza para operaciones que Hestia no expone mediante
        sus comandos, por ejemplo usuarios adicionales de una misma DB.
        """

        command = [
            "mariadb",
            "-e",
            sql,
        ]

        return self._run(command)

    def database_exists(self, database: str) -> bool:
        """Return True if the MariaDB database exists."""

        database_q = self._quote_mysql_string(database)

        result = self._run(
            [
                "mariadb",
                "-N",
                "-B",
                "-e",
                (
                    "SELECT SCHEMA_NAME "
                    "FROM INFORMATION_SCHEMA.SCHEMATA "
                    f"WHERE SCHEMA_NAME = {database_q};"
                ),
            ]
        )

        return result.strip() == database

    def database_table_count(
        self,
        database: str,
    ) -> int:
        """Return the number of tables in a MariaDB database."""

        database_q = self._quote_mysql_string(database)

        result = self._run(
            [
                "mariadb",
                "-N",
                "-B",
                "-e",
                (
                    "SELECT COUNT(*) "
                    "FROM INFORMATION_SCHEMA.TABLES "
                    f"WHERE TABLE_SCHEMA = {database_q} "
                    "AND TABLE_TYPE = 'BASE TABLE';"
                ),
            ]
        )

        value = result.strip()

        if not value:
            raise RuntimeError(
                f"No se pudo obtener la cantidad de tablas "
                f"de {database}"
            )

        return int(value)

    def database_user_exists(
        self,
        username: str,
        host: str = "%",
    ) -> bool:
        """Return True if the MariaDB user@host exists."""

        username_q = self._quote_mysql_string(username)
        host_q = self._quote_mysql_string(host)

        result = self._run(
            [
                "mariadb",
                "-N",
                "-B",
                "-e",
                (
                    "SELECT COUNT(*) "
                    "FROM mysql.user "
                    f"WHERE User = {username_q} "
                    f"AND Host = {host_q};"
                ),
            ]
        )

        return result.strip() == "1"

    def database_user_grants(
        self,
        username: str,
        host: str = "%",
        database: str | None = None,
    ) -> list[str]:
        """Return SHOW GRANTS output for a MariaDB user@host.

        If database is provided, only grants referring to that
        database are returned.
        """

        username_q = self._quote_mysql_identifier(username)
        host_q = self._quote_mysql_string(host)

        result = self._run(
            [
                "mariadb",
                "-N",
                "-B",
                "-e",
                f"SHOW GRANTS FOR {username_q}@{host_q};",
            ]
        )

        grants = [
            line.strip()
            for line in result.splitlines()
            if line.strip()
        ]

        if database is None:
            return grants

        database_q = database.replace("`", "``")

        database_marker = f"`{database_q}`."

        return [
            grant
            for grant in grants
            if database_marker in grant
        ]

    def create_database_user(
        self,
        username: str,
        password: str,
        host: str = "%",
    ) -> str:
        """
        Crea un usuario adicional de MariaDB.

        El usuario se crea como:

            'username'@'host'

        No se utiliza para el usuario principal de Hestia,
        que debe ser creado mediante v-add-database.
        """

        username_sql = self._quote_mysql_identifier(username)
        host_sql = self._quote_mysql_string(host)
        password_sql = self._quote_mysql_string(password)

        sql = (
            f"CREATE USER {username_sql}@{host_sql} "
            f"IDENTIFIED BY {password_sql};"
        )

        return self.execute_mariadb(sql)

    def grant_database_privileges(
        self,
        username: str,
        database: str,
        host: str = "%",
    ) -> str:
        """
        Otorga privilegios completos sobre una base a un usuario.
        """

        username_sql = self._quote_mysql_identifier(username)
        database_sql = self._quote_mysql_identifier(database)
        host_sql = self._quote_mysql_string(host)

        sql = (
            f"GRANT ALL PRIVILEGES "
            f"ON {database_sql}.* "
            f"TO {username_sql}@{host_sql};"
        )

        return self.execute_mariadb(sql)

    def flush_mariadb_privileges(self) -> str:
        """
        Recarga las tablas de privilegios de MariaDB.
        """

        return self.execute_mariadb(
            "FLUSH PRIVILEGES;"
        )

    def list_database_users(
        self,
        username: str | None = None,
    ) -> list[tuple[str, str]]:
        """
        Lista usuarios MariaDB y sus hosts.
        """

        if username is None:
            sql = (
                "SELECT User, Host "
                "FROM mysql.user "
                "ORDER BY User, Host;"
            )
        else:
            username_sql = self._quote_mysql_string(username)

            sql = (
                "SELECT User, Host "
                "FROM mysql.user "
                f"WHERE User = {username_sql} "
                "ORDER BY Host;"
            )

        output = self.execute_mariadb(sql)

        users: list[tuple[str, str]] = []

        for line in output.splitlines():

            line = line.strip()

            if not line or line.startswith("User"):
                continue

            parts = line.split()

            if len(parts) >= 2:
                users.append(
                    (
                        parts[0],
                        parts[1],
                    )
                )

        return users

    def list_database_grants(
        self,
        username: str,
        host: str = "%",
    ) -> list[str]:
        """
        Obtiene los GRANT de un usuario MariaDB.
        """

        username_sql = self._quote_mysql_identifier(username)
        host_sql = self._quote_mysql_string(host)

        sql = (
            f"SHOW GRANTS FOR "
            f"{username_sql}@{host_sql};"
        )

        output = self.execute_mariadb(sql)

        return [
            line.strip()
            for line in output.splitlines()
            if line.strip()
        ]

    @staticmethod
    def _quote_mysql_identifier(
        value: str,
    ) -> str:
        """
        Escapa un identificador MySQL/MariaDB.

        Ejemplo:

            estudiorsi_dbuser
            →
            `estudiorsi_dbuser`
        """

        return "`" + value.replace("`", "``") + "`"

    @staticmethod
    def _quote_mysql_string(
        value: str,
    ) -> str:
        """
        Escapa una cadena SQL para MariaDB.
        """

        escaped = (
            value
            .replace("\\", "\\\\")
            .replace("'", "\\'")
        )

        return "'" + escaped + "'"
