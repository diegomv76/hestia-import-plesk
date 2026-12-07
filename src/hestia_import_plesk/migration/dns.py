from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from hestia_import_plesk.plesk.parser import DnsRecordInfo, DomainInfo


@dataclass
class HestiaDnsRecord:
    name: str
    record_type: str
    value: str
    priority: str | None = None
    category: str = "normal"

@dataclass
class DnsOperation:
    action: str
    record: HestiaDnsRecord
    reason: str | None = None

class DnsMigration:
    """
    Convierte los registros DNS obtenidos desde Plesk
    al formato que utiliza Hestia.

    Este módulo NO ejecuta comandos de Hestia.
    Solamente transforma los datos.
    """

    def __init__(
        self,
        domain: DomainInfo,
        source_ip: str,
        destination_ip: str,
    ) -> None:
        self.domain = domain
        self.source_ip = source_ip
        self.destination_ip = destination_ip

    def normalize_name(self, name: str) -> str:
        """
        Convierte un nombre DNS FQDN de Plesk a un nombre
        relativo compatible con Hestia.

        Ejemplos:

            pro-art.com.ar.                    -> @
            www.pro-art.com.ar.                -> www
            mail.pro-art.com.ar.               -> mail
            _dmarc.pro-art.com.ar.             -> _dmarc
            _caldav._tcp.pro-art.com.ar.       -> _caldav._tcp
        """
        name = name.rstrip(".")
        domain = self.domain.name.rstrip(".")

        if name == domain:
            return "@"

        suffix = f".{domain}"

        if name.endswith(suffix):
            return name[: -len(suffix)]

        # Si Plesk entrega un nombre que no pertenece al dominio,
        # lo conservamos tal cual.
        return name

    def normalize_value(self, value: str) -> str:
        """
        Normaliza valores DNS básicos.

        Por ahora no modificamos IPs ni targets.
        """
        return value.rstrip(".")

    def classify_record(self, record: HestiaDnsRecord) -> str:
        """
        Clasifica un registro DNS ya convertido.

        normal:
            Registro DNS común que puede migrarse directamente.

        special:
            Registro que requiere tratamiento específico
            durante la creación en Hestia.

        legacy:
            Registro asociado a infraestructura heredada
            de cPanel/Plesk que no debe migrarse.

        managed:
            Registro que existe en Plesk pero que Hestia
            administra mediante su propia configuración.
        """

        record_type = record.record_type.upper()
        name = record.name.lower()

        # --------------------------------------------------
        # Registros administrados por Hestia
        # --------------------------------------------------

        # Los NS de Plesk no deben reemplazar los NS
        # que Hestia configura para su propia zona.
        if record_type == "NS":
            return "managed"

        # Hestia crea y administra su propio registro "mail"
        # como A/AAAA. No debemos copiar el CNAME mail
        # proveniente de Plesk.
        if record_type == "CNAME" and name == "mail":
            return "managed"

        # --------------------------------------------------
        # Infraestructura legacy de cPanel
        # --------------------------------------------------

        if record_type == "A" and name in {
            "cpanel",
            "webdisk",
            "cpcalendars",
            "cpcontacts",
            "whm",
        }:
            return "legacy"

        if record_type == "SRV":
            if (
                "cpanel.net" in record.value.lower()
                or "cpanel90.thservidores.com"
                in record.value.lower()
            ):
                return "legacy"

            return "special"

        # --------------------------------------------------
        # Registros que requieren tratamiento especial
        # --------------------------------------------------

        if record_type == "MX":
            return "special"

        if record_type == "TXT" and "_domainkey" in name:
            return "special"

        # --------------------------------------------------
        # Registros normales
        # --------------------------------------------------

        return "normal"

    def convert_record(
        self,
        record: DnsRecordInfo,
    ) -> HestiaDnsRecord | None:
        """
        Convierte un registro individual de Plesk.

        Devuelve None cuando el registro no debe migrarse.
        """

        record_type = record.record_type.upper()

        name = self.normalize_name(record.name)
        value = self.normalize_value(record.value)

        if record_type in {"A", "AAAA"} and value == self.source_ip:
            value = self.destination_ip

        if record_type == "MX":
            return HestiaDnsRecord(
                name=name,
                record_type="MX",
                value=value,
                priority=record.options,
            )

        if record_type == "SRV":
            if not record.options:
                raise ValueError(
                    f"Registro SRV sin opciones: {record.name}"
                )

            srv_parts = record.options.split()

            if len(srv_parts) != 3:
                raise ValueError(
                    f"Formato SRV inválido para {record.name}: "
                    f"{record.options!r}"
                )

            priority, weight, port = srv_parts

            return HestiaDnsRecord(
                name=name,
                record_type="SRV",
                value=f"{weight} {port} {value}",
                priority=priority,
            )

        if record_type in {
            "A",
            "AAAA",
            "CNAME",
            "TXT",
            "NS",
            "PTR",
            "CAA",
        }:
            return HestiaDnsRecord(
                name=name,
                record_type=record_type,
                value=value,
            )

        # No descartamos silenciosamente registros desconocidos.
        # En esta etapa simplemente no los convertimos.
        return None

    def convert_records(
        self,
        records: Iterable[DnsRecordInfo] | None = None,
    ) -> list[HestiaDnsRecord]:
        """
        Convierte y clasifica todos los registros DNS del dominio.
        """
        if records is None:
            records = self.domain.dns_records

        result: list[HestiaDnsRecord] = []

        for record in records:
            converted = self.convert_record(record)

            if converted is not None:
                converted.category = self.classify_record(converted)
                result.append(converted)

        return result

    def build_plan(
        self,
        records: Iterable[DnsRecordInfo] | None = None,
    ) -> list[DnsOperation]:
        """
        Genera un plan de migración DNS.

        No ejecuta ninguna operación sobre Hestia.

        Acciones:

        IGNORE
            Registro administrado por Hestia o que no debe
            migrarse desde Plesk.

        REVIEW
            Registro que requiere tratamiento especial o
            revisión manual.

        ADD
            Registro normal que debe incorporarse a Hestia.
        """

        converted_records = self.convert_records(records)

        operations: list[DnsOperation] = []

        for record in converted_records:

            # --------------------------------------------------
            # Registros administrados por Hestia
            # --------------------------------------------------

            if record.category == "managed":
                operations.append(
                    DnsOperation(
                        action="IGNORE",
                        record=record,
                        reason=(
                            "Registro administrado por Hestia; "
                            "no se migra desde Plesk."
                        ),
                    )
                )
                continue

            # --------------------------------------------------
            # Infraestructura legacy
            # --------------------------------------------------

            if record.category == "legacy":
                operations.append(
                    DnsOperation(
                        action="REVIEW",
                        record=record,
                        reason=(
                            "Registro asociado a infraestructura "
                            "legacy de cPanel."
                        ),
                    )
                )
                continue

            # --------------------------------------------------
            # Registros especiales
            # --------------------------------------------------

            if record.category == "special":
                operations.append(
                    DnsOperation(
                        action="REVIEW",
                        record=record,
                        reason=(
                            "Registro requiere tratamiento específico."
                        ),
                    )
                )
                continue

            # --------------------------------------------------
            # Registros normales
            # --------------------------------------------------

            operations.append(
                DnsOperation(
                    action="ADD",
                    record=record,
                )
            )

        return operations
