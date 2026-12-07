from __future__ import annotations

import argparse
import re
import subprocess
from pathlib import Path

from .hestia.client import HestiaClient
from .migration.database import DatabaseMigration
from .migration.mail import MailMigration
from .migration.web import WebMigration
from .plesk.inventory import load_domain


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Importador Plesk -> Hestia"
    )

    parser.add_argument(
        "--backup",
        type=Path,
        required=True,
        help="Directorio raíz del backup de Plesk",
    )

    parser.add_argument(
        "--user",
        help="Usuario destino en Hestia. Si no se indica, se autodetecta",
    )

    parser.add_argument(
        "--domain",
        help="Dominio a migrar. Si no se indica, se autodetecta",
    )

    parser.add_argument(
        "--database",
        help="Base de datos de origen",
    )

    parser.add_argument(
        "--primary-db-user",
        help=(
            "Usuario principal de la base de datos. "
            "Requerido cuando Plesk no marca uno como default."
        ),
    )

    parser.add_argument(
        "--web",
        action="store_true",
        help="Migrar los archivos web",
    )

    parser.add_argument(
        "--mail",
        action="store_true",
        help="Migrar mailboxes y contenido de correo",
    )

    parser.add_argument(
        "--mailbox",
        help="Mailbox específico a migrar. Si no se indica, se migran todos.",
    )

    parser.add_argument(
        "--execute",
        action="store_true",
        help="Ejecutar la migración real",
    )

    return parser

def autodetect_backup(backup_path: Path) -> tuple[str, str]:
    """
    Detecta automáticamente el dominio y el usuario
    a partir de la estructura del backup Plesk.
    """

    domains_path = backup_path / "domains"

    if not domains_path.is_dir():
        raise RuntimeError(
            f"No existe el directorio de dominios en el backup: "
            f"{domains_path}"
        )

    domain_dirs = sorted(
        path
        for path in domains_path.iterdir()
        if path.is_dir()
    )

    if not domain_dirs:
        raise RuntimeError(
            f"No se encontraron dominios en el backup: "
            f"{domains_path}"
        )

    if len(domain_dirs) > 1:
        raise RuntimeError(
            "El backup contiene múltiples dominios. "
            "Debe indicarse --domain explícitamente: "
            + ", ".join(path.name for path in domain_dirs)
        )

    domain_name = domain_dirs[0].name

    domain = load_domain(
        backup_path,
        domain_name,
    )

    if domain is None:
        raise RuntimeError(
            f"No se pudo analizar el dominio {domain_name} "
            "del backup."
        )

    if not domain.sysuser:
        raise RuntimeError(
            f"No se pudo determinar el usuario Plesk "
            f"para el dominio {domain_name}."
        )

    return domain_name, domain.sysuser

def autodetect_primary_db_user(
    backup_domain_path: Path,
    web_root: str,
    databases,
    database_name: str | None = None,
) -> str | None:
    """
    Detecta automáticamente el usuario principal de DB
    a partir de wp-config.php dentro del web root.
    """

    if not databases:
        return None

    archives = sorted(
        backup_domain_path.glob(
            "backup_user-data_*.tzst"
        )
    )

    if not archives:
        return None

    if len(archives) > 1:
        raise RuntimeError(
            "Se encontraron múltiples archivos "
            "backup_user-data_*.tzst."
        )

    archive = archives[0]

    database_names = {
        database.name
        for database in databases
    }

    if database_name:
        database_names = {database_name}

    # ------------------------------------------------------------
    # Listar archivos del web root
    # ------------------------------------------------------------

    result = subprocess.run(
        [
            "bash",
            "-c",
            (
                "zstd -dc \"$1\" | "
                "tar -tf -"
            ),
            "bash",
            str(archive),
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    if result.returncode != 0:
        raise RuntimeError(
            "No se pudo leer el backup user-data: "
            f"{result.stderr.strip()}"
        )

    prefix = web_root.strip("/") + "/"

    wp_configs = [
        path
        for path in result.stdout.splitlines()
        if path.startswith(prefix)
        and path.endswith("wp-config.php")
    ]

    if not wp_configs:
        return None

    detected: dict[str, set[str]] = {}

    # ------------------------------------------------------------
    # Analizar wp-config.php
    # ------------------------------------------------------------

    for wp_config in wp_configs:

        result = subprocess.run(
            [
                "bash",
                "-c",
                (
                    "zstd -dc \"$1\" | "
                    "tar -xOf - \"$2\""
                ),
                "bash",
                str(archive),
                wp_config,
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        if result.returncode != 0:
            continue

        content = result.stdout

        db_name_match = re.search(
            r"define\s*\(\s*['\"]DB_NAME['\"]\s*,"
            r"\s*['\"]([^'\"]+)['\"]",
            content,
            re.IGNORECASE,
        )

        db_user_match = re.search(
            r"define\s*\(\s*['\"]DB_USER['\"]\s*,"
            r"\s*['\"]([^'\"]+)['\"]",
            content,
            re.IGNORECASE,
        )

        if not db_name_match or not db_user_match:
            continue

        db_name = db_name_match.group(1)
        db_user = db_user_match.group(1)

        if db_name not in database_names:
            continue

        detected.setdefault(
            db_name,
            set(),
        ).add(db_user)

    # ------------------------------------------------------------
    # Resolver
    # ------------------------------------------------------------

    if database_name:
        users = detected.get(
            database_name,
            set(),
        )

        if len(users) == 1:
            return next(iter(users))

        return None

    all_users = set()

    for users in detected.values():
        all_users.update(users)

    if len(all_users) == 1:
        return next(iter(all_users))

    return None

def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    # =============================================================
    # AUTODETECCIÓN DEL BACKUP
    # =============================================================

    detected_domain, detected_user = autodetect_backup(
        args.backup
    )

    if args.domain:
        domain_name = args.domain
    else:
        domain_name = detected_domain

    if args.user:
        hestia_user = args.user
    else:
        hestia_user = detected_user

    print("Cargando inventario Plesk...")
    print(f"Backup:  {args.backup}")
    print(f"Domain:  {domain_name}")
    print(f"Database: {args.database}")
    print(f"Hestia user: {hestia_user}")

    domain = load_domain(
        args.backup,
        domain_name,
    )

    if domain is None:
        raise RuntimeError(
            f"No se encontró el dominio "
            f"{domain_name} en el backup"
        )

    backup_domain_path = (
        args.backup
        / "domains"
        / domain_name
    )

    if not backup_domain_path.is_dir():
        raise RuntimeError(
            f"No existe el directorio del dominio: "
            f"{backup_domain_path}"
        )

    # =============================================================
    # AUTODETECCIÓN PRIMARY DB USER
    # =============================================================

    primary_db_user = args.primary_db_user

    if primary_db_user is None:
        primary_db_user = autodetect_primary_db_user(
            backup_domain_path,
            domain.web_root,
            domain.databases,
            args.database,
       )

    if primary_db_user:
        print(
            f"Primary DB user: {primary_db_user}"
        )
    else:
        print(
            "Primary DB user: no se pudo autodetectar"
        )

    # =============================================================
    # MODO DE MIGRACIÓN
    # =============================================================

    migrate_all = (
        not args.database
        and not args.web
        and not args.mail
    )

    # =============================================================
    # PLESK BACKUP INVENTORY
    # =============================================================

    if migrate_all:
        print()
        print("=" * 50)
        print("PLESK BACKUP INVENTORY")
        print("=" * 50)

        print(f"Domain:      {domain.name}")
        print(f"Hestia user: {hestia_user}")

        web_archives = sorted(
            backup_domain_path.glob(
                "backup_user-data_*.tzst"
            )
        )

        mail_archives = sorted(
            backup_domain_path.glob(
                "backup_domainmail_*.tzst"
            )
        )

        print()
        print(
            f"WEB       : "
            f"{'YES' if web_archives else 'NO'}"
        )

        print(
            f"DATABASES : "
            f"{len(domain.databases)}"
        )

        print(
            f"MAIL      : "
            f"{len(domain.mailusers)}"
        )

        print("DNS       : IGNORED")
        print("SSL       : IGNORED")

    if (args.database or migrate_all) and not primary_db_user:
        raise RuntimeError(
            "No se pudo determinar automáticamente "
            "el usuario principal de la base de datos. "
            "Debe indicarse explícitamente con "
            "--primary-db-user."
        )

    hestia = HestiaClient(
        use_sudo=True,
    )

    # =============================================================
    # GLOBAL PRE-FLIGHT
    # =============================================================
    
    if migrate_all and args.execute:
    
        print()
        print("=" * 50)
        print("GLOBAL PRE-FLIGHT")
        print("=" * 50)
    
        preflight_errors = []
    
        # =========================================================
        # WEB
        # =========================================================
    
        print()
        print("WEB")
        print("---")
    
        web_archive_candidates = sorted(
            backup_domain_path.glob("backup_user-data_*.tzst")
        )
    
        if not web_archive_candidates:
            error = (
                "No se encontró el backup de archivos web."
            )
    
            print(f"WEB PRE-FLIGHT: ERROR: {error}")
            preflight_errors.append(f"WEB: {error}")
    
        else:
            web_archive = web_archive_candidates[-1]
    
            web_preflight = WebMigration(
                archive=web_archive,
                web_root=domain.web_root,
                hestia_user=hestia_user,
            )
    
            try:
                web_info = web_preflight.preflight()
    
                print(
                    f"WEB PRE-FLIGHT: OK "
                    f"({web_info.entries} entradas, "
                    f"{web_info.bytes} bytes)"
                )
    
            except Exception as exc:
                error = str(exc)
    
                print(
                    f"WEB PRE-FLIGHT: ERROR: {error}"
                )
    
                preflight_errors.append(
                    f"WEB: {error}"
                )
    
        # =========================================================
        # DATABASE
        # =========================================================
    
        print()
        print("DATABASE")
        print("--------")
    
        databases = domain.databases
    
        print(
            f"Databases detected: {len(databases)}"
        )
    
        if not databases:
            print("DATABASE PRE-FLIGHT: OK (no databases)")
    
        else:
    
            for database in databases:
    
                print()
                print(f"Database: {database.name}")
    
                database_preflight = DatabaseMigration(
                    backup_domain_path=backup_domain_path,
                    domain=domain,
                    hestia_user=hestia_user,
                    hestia_client=hestia,
                    primary_user=primary_db_user,
                )
    
                try:
    
                    database_preflight.preflight(
                        database
                    )
    
                    print(
                        f"DATABASE PRE-FLIGHT: OK "
                        f"({database.name})"
                    )
    
                except Exception as exc:
    
                    error = str(exc)
    
                    print(
                        f"DATABASE PRE-FLIGHT: ERROR: "
                        f"{error}"
                    )
    
                    preflight_errors.append(
                        f"DATABASE {database.name}: {error}"
                    )
    
        # =========================================================
        # MAIL
        # =========================================================
    
        print()
        print("MAIL")
        print("----")
    
        mail_archive_candidates = sorted(
            backup_domain_path.glob("backup_domainmail_*.tzst")
        )
    
        if not mail_archive_candidates:
    
            error = (
                "No se encontró el backup de correo."
            )
    
            print(
                f"MAIL PRE-FLIGHT: ERROR: {error}"
            )
    
            preflight_errors.append(
                f"MAIL: {error}"
            )
    
        else:
    
            mail_archive = mail_archive_candidates[-1]
    
            mailboxes = [
                mailuser.name
                for mailuser in domain.mailusers
                if (
                    mailuser.mailbox is not None
                    and mailuser.mailbox.enabled
                    and mailuser.mailbox.delivery
                )
            ]
    
            if not mailboxes:
    
                error = (
                    "No se encontraron mailboxes "
                    "habilitados para migrar."
                )
    
                print(
                    f"MAIL PRE-FLIGHT: ERROR: {error}"
                )
    
                preflight_errors.append(
                    f"MAIL: {error}"
                )
    
            else:
    
                mail_preflight = MailMigration(
                    archive=mail_archive,
                    domain=domain_name,
                    mailboxes=mailboxes,
                    hestia_user=hestia_user,
                    hestia_client=hestia,
                )
    
                try:
    
                    mail_info = mail_preflight.preflight()
    
                    print(
                        f"MAIL PRE-FLIGHT: OK "
                        f"({len(mail_info.mailboxes)} "
                        f"mailboxes, "
                        f"{mail_info.bytes} bytes)"
                    )
    
                except Exception as exc:
    
                    error = str(exc)
    
                    print(
                        f"MAIL PRE-FLIGHT: ERROR: "
                        f"{error}"
                    )
    
                    preflight_errors.append(
                        f"MAIL: {error}"
                    )
    
        # =========================================================
        # RESULTADO GLOBAL
        # =========================================================
    
        print()
    
        if preflight_errors:
    
            print("=" * 50)
            print("GLOBAL PRE-FLIGHT: FAILED")
            print("=" * 50)
    
            print()
            print("Problemas detectados:")
    
            for error in preflight_errors:
                print(f"  - {error}")
    
            print()
    
            raise RuntimeError(
                "El GLOBAL PRE-FLIGHT detectó "
                f"{len(preflight_errors)} problema(s). "
                "No se ejecutará ninguna migración."
            )
    
        print("=" * 50)
        print("GLOBAL PRE-FLIGHT: OK")
        print("=" * 50)

    # =============================================================
    # DATABASE
    # =============================================================

    if args.database or migrate_all:

        if args.database:
            databases = [
                item
                for item in domain.databases
                if item.name == args.database
            ]

            if not databases:
                raise RuntimeError(
                    f"No se encontró la base de datos "
                    f"{args.database} en el dominio "
                    f"{domain_name}"
                )

        else:
            databases = domain.databases

        if databases:
            print()
            print("=" * 50)
            print("DATABASE MIGRATION")
            print("=" * 50)

            print(
                f"Databases detected: {len(databases)}"
            )

            for database in databases:

                print()
                print(
                    f"Database: {database.name}"
                )

                migration = DatabaseMigration(
                    backup_domain_path=backup_domain_path,
                    domain=domain,
                    hestia_user=hestia_user,
                    hestia_client=hestia,
                    primary_user=primary_db_user,
                )

                migration.migrate(
                    database=database,
                    dry_run=not args.execute,
                )

        elif args.database:
            raise RuntimeError(
                f"El dominio {domain_name} "
                "no contiene bases de datos en el backup."
            )

    # =============================================================
    # WEB
    # =============================================================

    if args.web  or migrate_all:

        print()
        print("=" * 50)
        print("WEB MIGRATION")
        print("=" * 50)

        # ---------------------------------------------------------
        # HESTIA WEB DOMAIN
        # ---------------------------------------------------------

        domain_created = False

        if hestia.web_domain_exists(
            hestia_user,
            domain_name,
        ):
            print()
            print("HESTIA WEB DOMAIN")
            print("----------------")
            print(f"Domain: {domain_name}")
            print("Status: EXISTS")
            print(f"User:   {hestia_user}")

        else:
            print()
            print("HESTIA WEB DOMAIN")
            print("----------------")
            print(f"Domain: {domain_name}")
            print("Status: DOES NOT EXIST")

            if args.execute:
                print("Action: creating domain...")

                hestia.add_web_domain(
                    hestia_user,
                    domain_name,
                )

                domain_created = True

                print("Domain created: OK")

                # Hestia creates default files in public_html.
                # Remove them before restoring the Plesk backup.
                default_web_files = [
                    Path("/home")
                    / hestia_user
                    / "web"
                    / domain_name
                    / "public_html"
                    / "index.html",
                    Path("/home")
                    / hestia_user
                    / "web"
                    / domain_name
                    / "public_html"
                    / "robots.txt",
                ]

                for default_file in default_web_files:
                    if default_file.exists():
                        default_file.unlink()
                        print(
                            f"Removed Hestia default file: "
                            f"{default_file}"
                        )

            else:
                print(
                    "Action: would create domain "
                    "(dry-run)"
                )

        # ---------------------------------------------------------
        # WEB BACKUP
        # ---------------------------------------------------------

        web_archive_candidates = sorted(
            backup_domain_path.glob(
                "backup_user-data_*.tzst"
            )
        )

        if not web_archive_candidates:
            raise RuntimeError(
                "No se encontró el backup de archivos web "
                f"en {backup_domain_path}"
            )

        web_archive = web_archive_candidates[-1]

        web_migration = WebMigration(
            archive=web_archive,
            web_root=domain.web_root,
            hestia_user=hestia_user,
        )

        web_info = web_migration.inspect()

        print()
        print("WEB BACKUP")
        print("----------")
        print(f"Archive:  {web_info.archive}")
        print(f"Web root: {web_info.web_root}")
        print(f"Entries:  {web_info.entries}")
        print(f"Bytes:    {web_info.bytes}")

        destination = (
            Path("/home")
            / hestia_user
            / "web"
            / domain_name
            / "public_html"
        )

        print()
        print("WEB DESTINATION")
        print("----------------")
        print(f"Destination: {destination}")

        try:

            web_migration.migrate(
                destination=destination,
                dry_run=not args.execute,
            )

        except Exception:

            if domain_created:
                print()
                print("WEB ROLLBACK")
                print("------------")
                print(
                    "Removing Hestia domain "
                    f"{domain_name}..."
                )

                try:
                    hestia.delete_web_domain(
                        hestia_user,
                        domain_name,
                    )

                    print("Domain removed: OK")

                except Exception as rollback_error:
                    print(
                        "WARNING: could not remove "
                        "the Hestia domain:"
                    )
                    print(rollback_error)

            raise

    # =============================================================
    # MAIL
    # =============================================================

    if args.mail or migrate_all:
        print()
        print("=" * 50)
        print("MAIL MIGRATION")
        print("=" * 50)

        mail_archive_candidates = sorted(
            backup_domain_path.glob(
                "backup_domainmail_*.tzst"
            )
        )

        if not mail_archive_candidates:
            raise RuntimeError(
                "No se encontró el backup de correo "
                f"en {backup_domain_path}"
            )

        mail_archive = mail_archive_candidates[-1]

        mailboxes = [
            mailuser.name
            for mailuser in domain.mailusers
            if (
                mailuser.mailbox is not None
                and mailuser.mailbox.enabled
                and mailuser.mailbox.delivery
                and (
                    args.mailbox is None
                    or mailuser.name == args.mailbox
                )
            )
        ]

        if not mailboxes:
            if args.mailbox:
                raise RuntimeError(
                    f"No se encontró el mailbox "
                    f"'{args.mailbox}' habilitado para migrar."
                )

            print(
                "No se encontraron mailboxes habilitados "
                "para migrar."
            )

        else:
            mail_migration = MailMigration(
                archive=mail_archive,
                domain=domain_name,
                mailboxes=mailboxes,
                hestia_user=hestia_user,
                hestia_client=hestia,
            )

            mail_migration.migrate(
                dry_run=not args.execute,
            )

if __name__ == "__main__":
    main()

