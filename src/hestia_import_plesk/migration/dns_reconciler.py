from __future__ import annotations

from dataclasses import dataclass

from hestia_import_plesk.hestia.client import (
    HestiaClient,
    HestiaDnsRecord,
)
from hestia_import_plesk.migration.dns import (
    DnsMigration,
    DnsOperation,
    HestiaDnsRecord as DesiredDnsRecord,
)
from hestia_import_plesk.plesk.parser import DomainInfo


@dataclass
class DnsReconcileOperation:
    action: str
    desired: DesiredDnsRecord | None = None
    existing: HestiaDnsRecord | None = None
    reason: str | None = None


class DnsReconciler:
    """
    Compara los registros DNS deseados provenientes de Plesk
    contra los registros existentes en Hestia.

    Este módulo genera un plan.
    No modifica Hestia.
    """

    def __init__(
        self,
        client: HestiaClient,
        domain: DomainInfo,
        user: str,
        source_ip: str,
        destination_ip: str,
    ) -> None:
        self.client = client
        self.domain = domain
        self.user = user

        self.migration = DnsMigration(
            domain=domain,
            source_ip=source_ip,
            destination_ip=destination_ip,
        )

    @staticmethod
    def _canonical_name(name: str) -> str:
        name = name.strip().rstrip(".")

        if not name:
            return "@"

        return name.lower()

    @staticmethod
    def _canonical_value(
        record_type: str,
        value: str,
    ) -> str:
        """
        Normaliza valores para poder comparar Plesk y Hestia.

        No modifica los valores reales que se van a migrar.
        Solamente se utiliza para comparación.
        """

        value = value.strip()

        record_type = record_type.upper()

        # Hestia puede devolver TXT entre comillas.
        if record_type == "TXT":
            if (
                len(value) >= 2
                and value.startswith('"')
                and value.endswith('"')
            ):
                value = value[1:-1]

            value = value.replace('\\"', '"')

            return value

        # Los targets DNS pueden venir como FQDN terminados en ".".
        if record_type in {
            "CNAME",
            "MX",
            "NS",
            "PTR",
        }:
            return value.rstrip(".").lower()

        return value

    @classmethod
    def _same_record(
        cls,
        desired: DesiredDnsRecord,
        existing: HestiaDnsRecord,
    ) -> bool:

        if cls._canonical_name(desired.name) != cls._canonical_name(
            existing.name
        ):
            return False

        if desired.record_type.upper() != existing.record_type.upper():
            return False

        if cls._canonical_value(
            desired.record_type,
            desired.value,
        ) != cls._canonical_value(
            existing.record_type,
            existing.value,
        ):
            return False

        desired_priority = desired.priority or None
        existing_priority = existing.priority or None

        return desired_priority == existing_priority

    def _find_matching_record(
        self,
        desired: DesiredDnsRecord,
        existing: list[HestiaDnsRecord],
        used_ids: set[int],
    ) -> HestiaDnsRecord | None:

        for record in existing:
            if record.id in used_ids:
                continue

            if self._same_record(desired, record):
                return record

        return None

    def build_plan(
        self,
        existing: list[HestiaDnsRecord] | None = None,
    ) -> list[DnsReconcileOperation]:
        """
        Genera el plan de reconciliación DNS.

        Si ``existing`` no se proporciona, consulta los registros
        actuales directamente en Hestia.

        Acciones:

        SKIP
            El registro ya existe exactamente.

        ADD
            El registro no existe.

        REPLACE
            Registro único existente con mismo nombre/tipo
            pero distinto valor.

        REVIEW
            Registro que requiere decisión manual o política
            específica.

        IGNORE
            Registro administrado por Hestia o que no debe
            participar de la reconciliación.
        """

        if existing is None:
            existing = self.client.list_dns_records(
                user=self.user,
                domain=self.domain.name,
            )

        desired_operations = self.migration.build_plan()

        operations: list[DnsReconcileOperation] = []

        used_existing_ids: set[int] = set()

        for operation in desired_operations:

            desired = operation.record
            record_type = desired.record_type.upper()

            # --------------------------------------------------
            # Registros que no deben tocarse
            # --------------------------------------------------

            if operation.action == "IGNORE":
                operations.append(
                    DnsReconcileOperation(
                        action="IGNORE",
                        desired=desired,
                        reason=operation.reason,
                    )
                )
                continue

            # --------------------------------------------------
            # Legacy / special
            # --------------------------------------------------

            if operation.action == "REVIEW":
                operations.append(
                    DnsReconcileOperation(
                        action="REVIEW",
                        desired=desired,
                        reason=operation.reason,
                    )
                )
                continue

            # --------------------------------------------------
            # Registros que nunca reemplazamos automáticamente
            # --------------------------------------------------

            if record_type in {
                "NS",
                "MX",
            }:
                match = self._find_matching_record(
                    desired=desired,
                    existing=existing,
                    used_ids=used_existing_ids,
                )

                if match is not None:
                    used_existing_ids.add(match.id)

                    operations.append(
                        DnsReconcileOperation(
                            action="SKIP",
                            desired=desired,
                            existing=match,
                            reason=(
                                "El registro ya existe exactamente."
                            ),
                        )
                    )
                else:
                    operations.append(
                        DnsReconcileOperation(
                            action="REVIEW",
                            desired=desired,
                            reason=(
                                f"Registro {record_type} requiere "
                                "revisión antes de agregarlo."
                            ),
                        )
                    )

                continue

            # --------------------------------------------------
            # Registros únicos
            # --------------------------------------------------

            match = self._find_matching_record(
                desired=desired,
                existing=existing,
                used_ids=used_existing_ids,
            )

            if match is not None:
                used_existing_ids.add(match.id)

                operations.append(
                    DnsReconcileOperation(
                        action="SKIP",
                        desired=desired,
                        existing=match,
                        reason="El registro ya existe.",
                    )
                )
                continue

            # Buscar conflicto del mismo nombre/tipo.
            conflict = None

            for record in existing:

                if record.id in used_existing_ids:
                    continue

                if (
                    self._canonical_name(desired.name)
                    == self._canonical_name(record.name)
                    and desired.record_type.upper()
                    == record.record_type.upper()
                ):
                    conflict = record
                    break

            if conflict is not None:
                used_existing_ids.add(conflict.id)

                operations.append(
                    DnsReconcileOperation(
                        action="REPLACE",
                        desired=desired,
                        existing=conflict,
                        reason=(
                            "Existe un registro único del mismo "
                            "nombre y tipo con distinto valor."
                        ),
                    )
                )

                continue

            operations.append(
                DnsReconcileOperation(
                    action="ADD",
                    desired=desired,
                    reason="El registro no existe en Hestia.",
                )
            )

        return operations
