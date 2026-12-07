from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .parser import DomainInfo, PleskBackupParser


@dataclass
class BackupInventory:
    backup_path: Path
    info_xml: Path
    domains: list[DomainInfo]


def find_info_xml(backup_path: Path) -> Path:
    candidates = list(
        backup_path.glob("backup_info_*.xml")
    )

    if not candidates:
        raise FileNotFoundError(
            f"No se encontró backup_info_*.xml en {backup_path}"
        )

    if len(candidates) > 1:
        candidates.sort(
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )

    return candidates[0]

def load_domain(
    backup_path: Path,
    domain_name: str,
) -> DomainInfo:
    """
    Carga la información de un dominio desde su backup
    específico de Plesk.
    """

    backup_path = backup_path.resolve()

    if not backup_path.is_dir():
        raise ValueError(
            f"No existe el directorio: {backup_path}"
        )

    domain_path = (
        backup_path
        / "domains"
        / domain_name
    )

    if not domain_path.is_dir():
        raise FileNotFoundError(
            f"No existe el backup del dominio: "
            f"{domain_path}"
        )

    info_xml = find_info_xml(domain_path)

    parser = PleskBackupParser(info_xml)

    return parser.parse()

def load_inventory(backup_path: Path) -> BackupInventory:

    backup_path = backup_path.resolve()

    if not backup_path.is_dir():
        raise ValueError(
            f"No existe el directorio: {backup_path}"
        )

    info_xml = find_info_xml(backup_path)

    parser = PleskBackupParser(info_xml)

    domain = parser.parse()

    return BackupInventory(
        backup_path=backup_path,
        info_xml=info_xml,
        domains=[domain],
    )
