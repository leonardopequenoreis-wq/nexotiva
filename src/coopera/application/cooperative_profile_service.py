# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de Perfil de Módulos da Cooperativa e Modelos Opcionais de Catálogo (Trilha C — CND13 / D04).

Permite que cada pequena cooperativa ative apenas os módulos que utiliza e,
de forma estritamente opcional (opt-in), carregue um modelo de catálogo inicial
para sua cadeia produtiva sem jamais impor produtos da organização piloto.
"""

from __future__ import annotations

from collections.abc import Callable
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from coopera.application.dtos import (
    CatalogTemplateApplyResultDTO,
    CooperativeFeatureProfileDTO,
    ProductCreateDTO,
)
from coopera.application.product_service import ProductService
from coopera.application.session_context import SessionContext
from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.application.writing_turn import refuse_if_changed
from coopera.domain.entities import utc_now
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import AuditAction, Permission, SyncStatus
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import CooperativeFeatureProfileModel
from coopera.infrastructure.repositories.audit_repo import AuditRepository

# Modelos 100% opt-in por cadeia produtiva (D04: nunca aplicados automaticamente)
CATALOG_TEMPLATES: dict[str, tuple[str, list[tuple[str, str, str]]]] = {
    "AGROFLORESTAL": (
        "Agroflorestal e Sociobiodiversidade",
        [
            ("Açaí (Fruto)", "kg", "Fruticultura / SAF"),
            ("Cacau (Amêndoa Seca)", "kg", "Fruticultura / SAF"),
            ("Cupuaçu (Fruto)", "kg", "Fruticultura / SAF"),
            ("Castanha-do-Brasil", "kg", "Extrativismo"),
            ("Óleo de Andiroba", "L", "PFNM"),
        ],
    ),
    "HORTIFRUTI": (
        "Hortifrúti e Agricultura Familiar (PAA/PNAE)",
        [
            ("Alface Crespa", "maço", "Hortaliças"),
            ("Cheiro-Verde", "maço", "Hortaliças"),
            ("Tomate", "kg", "Legumes"),
            ("Banana Prata", "kg", "Frutas"),
            ("Laranja Pera", "kg", "Citros"),
        ],
    ),
    "MANDIOCA_FARINHA": (
        "Mandiocultura e Derivados",
        [
            ("Mandioca Raiz", "kg", "Raízes"),
            ("Farinha d'Água", "kg", "Derivados"),
            ("Farinha de Tapioca", "kg", "Derivados"),
            ("Goma de Tapioca", "kg", "Derivados"),
            ("Tucupi", "L", "Derivados"),
        ],
    ),
    "APICULTURA": (
        "Apicultura e Meliponicultura",
        [
            ("Mel de Abelha (Pote)", "kg", "Apicultura"),
            ("Própolis Bruta", "kg", "Apicultura"),
            ("Cera de Abelha", "kg", "Apicultura"),
            ("Pólen Apícola", "kg", "Apicultura"),
        ],
    ),
}


class CooperativeProfileService:
    """Gestão do perfil de módulos ativos e aplicação opt-in de catálogos-modelo."""

    def __init__(
        self,
        product_service: ProductService | None = None,
        audit_repo: AuditRepository | None = None,
        session_factory: Callable[[], Session] | None = None,
    ):
        self.product_service = product_service or ProductService()
        self.audit_repo = audit_repo or AuditRepository()
        self._session_factory = session_factory

    def _create_session(self) -> Session:
        factory = self._session_factory or get_session_factory()
        return factory()

    @staticmethod
    def _to_dto(row: CooperativeFeatureProfileModel) -> CooperativeFeatureProfileDTO:
        return CooperativeFeatureProfileDTO(
            cooperative_segment=row.cooperative_segment,
            enable_custody_fixation=row.enable_custody_fixation,
            enable_quality_inspection=row.enable_quality_inspection,
            enable_contracts_supply=row.enable_contracts_supply,
            enable_logistics=row.enable_logistics,
            enable_bank_reconciliation=row.enable_bank_reconciliation,
            enable_documents=row.enable_documents,
            notes=row.notes or "",
            version=row.version,
        )

    def get_profile(self) -> CooperativeFeatureProfileDTO:
        """Retorna o perfil de módulos salvo ou defaults seguros (somente leitura).

        A-N09 (Inc 186): exige operador logado; qualquer perfil lê (a janela principal monta as abas).
        """
        SessionContext.get_current_user()
        with self._create_session() as s:
            row = s.execute(
                select(CooperativeFeatureProfileModel).where(
                    CooperativeFeatureProfileModel.deleted_at.is_(None),
                    CooperativeFeatureProfileModel.profile_key == "default",
                )
            ).scalar_one_or_none()
            if row is None:
                return CooperativeFeatureProfileDTO(version=0)
            return self._to_dto(row)

    def save_profile(
        self, dto: CooperativeFeatureProfileDTO, *, expected_version: int | None = None
    ) -> CooperativeFeatureProfileDTO:
        """Persiste o perfil de módulos habilitados pela cooperativa.

        A07 (Inc 121): exige USER_MANAGE, a mesma permissão do botão e do diálogo de configurações
        da cooperativa (que também grava os dados institucionais com ela).
        """
        SessionContext.require_permission(Permission.USER_MANAGE)
        segment = (dto.cooperative_segment or "GERAL").strip()[:60] or "GERAL"
        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                now = utc_now()
                row = s.execute(
                    select(CooperativeFeatureProfileModel).where(
                        CooperativeFeatureProfileModel.deleted_at.is_(None),
                        CooperativeFeatureProfileModel.profile_key == "default",
                    )
                ).scalar_one_or_none()
                refuse_if_changed(expected_version, row.version if row else 0)
                if row is None:
                    row = CooperativeFeatureProfileModel(
                        id=str(uuid4()),
                        created_at=now,
                        updated_at=now,
                        deleted_at=None,
                        version=1,
                        device_id=coordinator.device_id,
                        sync_status=SyncStatus.LOCAL_ONLY.value,
                        profile_key="default",
                    )
                    s.add(row)
                    action = AuditAction.CREATE
                else:
                    row.updated_at = now
                    row.version += 1
                    action = AuditAction.UPDATE

                row.cooperative_segment = segment
                row.enable_custody_fixation = bool(dto.enable_custody_fixation)
                row.enable_quality_inspection = bool(dto.enable_quality_inspection)
                row.enable_contracts_supply = bool(dto.enable_contracts_supply)
                row.enable_logistics = bool(dto.enable_logistics)
                row.enable_bank_reconciliation = bool(dto.enable_bank_reconciliation)
                row.enable_documents = bool(dto.enable_documents)
                row.notes = (dto.notes or "").strip() or None
                s.flush()

                self.audit_repo.log(
                    action=action,
                    entity_name="CooperativeFeatureProfile",
                    entity_id=row.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "cooperative_segment": row.cooperative_segment,
                        "enable_custody_fixation": row.enable_custody_fixation,
                        "enable_quality_inspection": row.enable_quality_inspection,
                        "enable_contracts_supply": row.enable_contracts_supply,
                        "enable_logistics": row.enable_logistics,
                        "enable_bank_reconciliation": row.enable_bank_reconciliation,
                        "enable_documents": row.enable_documents,
                    },
                    session=s,
                )
                saved = self._to_dto(row)  # sem reler depois: uma falha de leitura pareceria falha de gravação
                s.commit()
                return saved
            except Exception:
                s.rollback()
                raise

    @staticmethod
    def list_catalog_templates() -> list[tuple[str, str, int]]:
        """Lista modelos opcionais de catálogo disponíveis `(chave, rótulo, qtd_produtos)`."""
        return [(k, v[0], len(v[1])) for k, v in CATALOG_TEMPLATES.items()]

    def preview_catalog_template(self, template_key: str) -> tuple[str, int, int]:
        """Calcula `(rótulo, a_criar, já_cadastrados)` sem alterar o catálogo (J1-02)."""
        SessionContext.require_permission(Permission.PRODUCTION_READ)
        key = (template_key or "").strip().upper()
        if key not in CATALOG_TEMPLATES:
            raise ValidationError("Modelo de catálogo não reconhecido.")

        label, items = CATALOG_TEMPLATES[key]
        existing = {
            p.name.strip().casefold()
            for p in self.product_service.list_products(include_inactive=True)
        }
        already_registered = sum(1 for name, _unit, _category in items if name.strip().casefold() in existing)
        to_create = len(items) - already_registered
        return label, to_create, already_registered

    def apply_catalog_template(self, template_key: str) -> CatalogTemplateApplyResultDTO:
        """Aplica de forma explícita e idempotente (opt-in) um modelo de catálogo por cadeia."""
        SessionContext.require_permission(Permission.PRODUCTION_WRITE)
        key = (template_key or "").strip().upper()
        if key not in CATALOG_TEMPLATES:
            raise ValidationError("Modelo de catálogo não reconhecido.")

        label, items = CATALOG_TEMPLATES[key]
        existing = {
            p.name.strip().casefold()
            for p in self.product_service.list_products(include_inactive=True)
        }
        created_names: list[str] = []
        skipped = 0
        for name, unit, category in items:
            if name.strip().casefold() in existing:
                skipped += 1
                continue
            self.product_service.create_product(
                ProductCreateDTO(name=name, default_unit=unit, category=category)
            )
            created_names.append(name)
            existing.add(name.strip().casefold())

        return CatalogTemplateApplyResultDTO(
            template_key=key,
            template_label=label,
            created_count=len(created_names),
            skipped_existing=skipped,
            created_names=created_names,
        )
