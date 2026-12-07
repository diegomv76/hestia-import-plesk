from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import xml.etree.ElementTree as ET


@dataclass
class DatabaseInfo:
    name: str
    db_type: str
    version: str | None = None
    charset: str | None = None
    collation: str | None = None
    dump_path: str | None = None
    server_host: str | None = None
    server_port: int | None = None

@dataclass
class DatabaseUserInfo:
    name: str
    role: str | None = None
    default: bool = False
    allowed_host: str | None = None

@dataclass
class MailboxInfo:
    name: str
    address: str
    enabled: bool = True
    delivery: bool = True
    mailbox_type: str | None = None
    backup_path: str | None = None


@dataclass
class MailUserInfo:
    name: str
    address: str
    forwarding_enabled: bool = False
    external_email: str | None = None
    mailbox: MailboxInfo | None = None


@dataclass
class DomainInfo:
    name: str
    sysuser: str | None = None
    web_root: str = "httpdocs"
    https: bool = False
    ssl_redirect: bool = False
    php_enabled: bool = False
    php_version: str | None = None
    php_handler_type: str | None = None
    php_handler_id: str | None = None

    databases: list[DatabaseInfo] = field(default_factory=list)
    database_users: list[DatabaseUserInfo] = field(default_factory=list)
    mailusers: list[MailUserInfo] = field(default_factory=list)
    dns_records: list[DnsRecordInfo] = field(default_factory=list)

@dataclass
class DnsRecordInfo:
    record_type: str
    name: str
    value: str
    options: str | None = None
    status: str | None = None

class PleskBackupParser:
    def __init__(self, xml_path: Path):
        self.xml_path = xml_path
        self.tree = ET.parse(xml_path)
        self.root = self.tree.getroot()

    @staticmethod
    def _normalize_dns_value(value: str) -> str:
        return value.replace("\\.", ".").replace("\\_", "_")

    def parse(self) -> DomainInfo:
        domain = self.root.find(".//domain")

        if domain is None:
            raise ValueError(
                f"No se encontró <domain> en {self.xml_path}"
            )

        name = domain.get("name")

        if not name:
            raise ValueError(
                f"El dominio no tiene atributo name: {self.xml_path}"
            )

        result = DomainInfo(name=name)

        self._parse_hosting(domain, result)
        self._parse_databases(domain, result)
        self._parse_mailboxes(domain, result)
        self._parse_dns(domain, result)

        return result

    def _parse_hosting(
        self,
        domain: ET.Element,
        result: DomainInfo,
    ) -> None:

        phosting = domain.find(".//phosting")

        if phosting is not None:
            result.web_root = phosting.get(
                "www-root",
                result.web_root,
            )

            result.https = (
                phosting.get("https", "").lower() == "true"
            )

            result.ssl_redirect = (
                phosting.get("sslRedirect", "").lower() == "true"
            )

            result.php_enabled = (
                phosting.get("wapp", "").lower() == "php"
            )

        sysuser = domain.find(".//sysuser")

        if sysuser is not None:
            result.sysuser = sysuser.get("name")

        scripting = domain.find(".//scripting")

        if scripting is not None:
            result.php_enabled = (
                scripting.get("php", "").lower() == "true"
            )

            result.php_handler_type = scripting.get(
                "php_handler_type"
            )

            result.php_version = scripting.get(
                "php_version"
            )

            result.php_handler_id = scripting.get(
                "php_handler_id"
            )

    def _parse_databases(
        self,
        domain: ET.Element,
        result: DomainInfo,
    ) -> None:

        databases = domain.find(".//databases")

        if databases is None:
            return

        # --------------------------------------------------------------
        # Bases de datos
        # --------------------------------------------------------------

        for database in databases.findall("database"):

            name = database.get("name")

            if not name:
                continue

            dump_path = None

            cid = database.find(
                "./content/cid[@type='sqldump']"
            )

            if cid is not None:
                dump_path = cid.get("path")

            db_server = database.find("./db-server")

            server_host = None
            server_port = None

            if db_server is not None:

                host_element = db_server.find("./host")

                if host_element is not None:
                    server_host = host_element.text

                port_element = db_server.find("./port")

                if port_element is not None and port_element.text:
                    server_port = int(port_element.text)

            result.databases.append(
                DatabaseInfo(
                    name=name,
                    db_type=database.get("type", ""),
                    version=database.get("version"),
                    charset=database.get("charset"),
                    collation=database.get("collation"),
                    dump_path=dump_path,
                    server_host=server_host,
                    server_port=server_port,
                )
            )

        # --------------------------------------------------------------
        # Usuarios de bases de datos
        #
        # Plesk guarda <dbusers> como bloque separado de <database>.
        # Por eso los mantenemos a nivel de DomainInfo y no dentro
        # de DatabaseInfo.
        # --------------------------------------------------------------

        dbusers = databases.find("dbusers")

        if dbusers is None:
            return

        for dbuser in dbusers.findall("dbuser"):

            name = dbuser.get("name")

            if not name:
                continue

            acl = dbuser.find("acl")

            allowed_host = None

            if acl is not None:

                allowed_host_element = acl.find(
                    "allowed-host"
                )

                if allowed_host_element is not None:
                    allowed_host = allowed_host_element.text

            result.database_users.append(
                DatabaseUserInfo(
                    name=name,
                    role=dbuser.get("role"),
                    default=(
                        dbuser.get("default", "false").lower()
                        == "true"
                    ),
                    allowed_host=allowed_host,
                )
            )


    def _parse_mailboxes(
        self,
        domain: ET.Element,
        result: DomainInfo,
    ) -> None:

        mailusers = self.root.find(".//mailusers")

        if mailusers is None:
            return

        for mailuser in mailusers.findall("mailuser"):

            name = mailuser.get("name")

            if not name:
                continue

            address = f"{name}@{result.name}"

            mailuser_info = MailUserInfo(
                name=name,
                address=address,
                forwarding_enabled=(
                    mailuser.get(
                        "forwarding-enabled",
                        "false",
                    ).lower()
                    == "true"
                ),
                external_email=mailuser.get(
                    "external-email"
                ),
            )

            mailbox = mailuser.find(
                "./preferences/mailbox"
            )

            if mailbox is not None:

                cid = mailbox.find(
                    "./content/cid"
                )

                backup_path = None

                if cid is not None:
                    backup_path = cid.get("offset")

                mailuser_info.mailbox = MailboxInfo(
                    name=name,
                    address=address,
                    enabled=(
                        mailbox.get(
                            "enabled",
                            "true",
                        ).lower()
                        == "true"
                    ),
                    delivery=(
                        mailbox.get(
                            "delivery",
                            "true",
                        ).lower()
                        == "true"
                    ),
                    mailbox_type=mailbox.get("type"),
                    backup_path=backup_path,
                )

            result.mailusers.append(mailuser_info)

    def _parse_dns(
        self,
        domain: ET.Element,
        result: DomainInfo,
    ) -> None:

        dns_zone = domain.find(".//dns-zone")

        if dns_zone is None:
            return

        for dnsrec in dns_zone.findall("dnsrec"):

            record_type = dnsrec.get("type")
            name = dnsrec.get("src")
            value = dnsrec.get("dst")

            if not record_type or not name or value is None:
                continue

            name = self._normalize_dns_value(name)
            value = self._normalize_dns_value(value)

            result.dns_records.append(
                DnsRecordInfo(
                    record_type=record_type,
                    name=name,
                    value=value,
                    options=dnsrec.get("opt") or None,
                    status=dnsrec.get("status"),
                )
            )
