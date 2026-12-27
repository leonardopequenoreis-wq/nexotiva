# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de aplicação para o Catálogo de Produtos da Cooperativa."""

from coopera.application.corrections import changed_fields, snapshot
from coopera.application.dtos import ProductCreateDTO, ProductDTO, ProductUpdateDTO
from coopera.application.session_context import SessionContext
from coopera.application.writing_turn import refuse_if_changed, writing_turn
from coopera.domain.entities import Product
from coopera.domain.exceptions import DuplicateEntityError, EntityNotFoundError, ValidationError
from coopera.domain.value_objects import AuditAction, Permission
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.product_repo import ProductRepository

_AUDITED = {
    "name": "name",
    "code": "code",
    "category": "category",
    "default_unit": "default_unit",
    "notes": "notes",
    "is_active": "is_active",
}


class ProductService:
    """Casos de uso para gestão do catálogo de produtos florestais e agropecuários."""

    def __init__(
        self,
        product_repo: ProductRepository | None = None,
        audit_repo: AuditRepository | None = None,
    ):
        self.product_repo = product_repo or ProductRepository()
        self.audit_repo = audit_repo or AuditRepository(session=self.product_repo.session)

    def _to_dto(self, entity: Product) -> ProductDTO:
        return ProductDTO(
            id=entity.id,
            name=entity.name,
            code=entity.code,
            category=entity.category,
            default_unit=entity.default_unit,
            is_active=entity.is_active,
            notes=entity.notes,
            version=entity.version,
        )

    def _refuse_repeated_code(self, code: str | None, product_id: str | None = None) -> None:
        """X-17 (27/12/2026): o banco recusava o código repetido com um erro que não dizia qual campo corrigir."""
        owner = self.product_repo.get_by_code(code) if code else None
        if owner is not None and owner.id != product_id:
            state = "" if owner.is_active else ", que está inativo"
            raise DuplicateEntityError(
                f"O código '{code}' já é do produto '{owner.name}'{state}. Use outro ou deixe o código em branco."
            )

    def create_product(self, dto: ProductCreateDTO) -> ProductDTO:
        """Cadastra um novo produto no catálogo com validação de unicidade por nome."""
        SessionContext.require_permission(Permission.PRODUCTION_WRITE)

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        existing = self.product_repo.get_by_name(dto.name)
        if existing:
            raise DuplicateEntityError(f"Já existe um produto com o nome '{dto.name}'.")

        code = (dto.code or "").strip() or None
        self._refuse_repeated_code(code)
        product = Product(
            name=dto.name.strip(),
            code=code,
            category=dto.category.strip() if dto.category else "Agroflorestal",
            default_unit=(dto.default_unit or "").strip().lower() or "kg",
            notes=dto.notes.strip() if dto.notes else None,
        )
        product.validate()

        session = self.product_repo.session
        try:
            saved = self.product_repo.add(product, commit=False)
            self.audit_repo.log(
                action=AuditAction.CREATE,
                entity_name="Product",
                entity_id=saved.id,
                user=operator_name,
                user_id=operator_id,
                details={"name": saved.name, "category": saved.category},
                session=session,
            )
            session.commit()
        except Exception:
            session.rollback()
            raise
        return self._to_dto(saved)

    def update_product(self, dto: ProductUpdateDTO, *, expected_version: int | None = None) -> ProductDTO:
        """Atualiza dados cadastrais de um produto."""
        SessionContext.require_permission(Permission.PRODUCTION_WRITE)

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        with writing_turn(self.product_repo) as session:
            product = self.product_repo.get_by_id(dto.id, fresh=True)
            refuse_if_changed(expected_version, product.version if product else None)
            if not product:
                raise EntityNotFoundError(f"Produto {dto.id} não encontrado.")

            # Valida colisão de nome
            if dto.name.strip().lower() != product.name.lower():
                existing = self.product_repo.get_by_name(dto.name)
                if existing and existing.id != product.id:
                    raise DuplicateEntityError(f"Já existe outro produto com o nome '{dto.name}'.")

            new_code = (dto.code or "").strip() or None
            if new_code != product.code:
                self._refuse_repeated_code(new_code, product.id)

            new_unit = (dto.default_unit or "").strip().lower() or "kg"
            if (
                new_unit.casefold() != product.default_unit.strip().casefold()
                and self.product_repo.has_operational_history(product.id)
            ):
                raise ValidationError(
                    "Não é possível alterar a unidade padrão de um produto que já possui histórico operacional, como estoque, contrato ou custo. "
                    "Cadastre um novo produto para trabalhar com outra unidade."
                )

            before = snapshot(product, _AUDITED)
            product.name = dto.name.strip()
            product.code = new_code
            product.category = dto.category.strip() if dto.category else "Agroflorestal"
            product.default_unit = new_unit
            product.notes = dto.notes.strip() if dto.notes else None
            product.is_active = dto.is_active
            product.mark_updated()
            product.validate()

            updated = self.product_repo.update(product, commit=False)
            self.audit_repo.log(
                action=AuditAction.UPDATE,
                entity_name="Product",
                entity_id=updated.id,
                user=operator_name,
                user_id=operator_id,
                details={
                    "name": updated.name,
                    "is_active": updated.is_active,
                    "changes": changed_fields(before, snapshot(updated, _AUDITED)),
                },
                session=session,
            )
        return self._to_dto(updated)

    def has_operational_history(self, product_id: str) -> bool:
        """Verifica se o produto já possui registros operacionais vinculados."""
        SessionContext.require_any_permission(
            Permission.PRODUCTION_READ,
            Permission.PRODUCTION_WRITE,
            Permission.INVENTORY_READ,
            Permission.SALES_READ,
        )
        return self.product_repo.has_operational_history(product_id)

    def get_product(self, product_id: str) -> ProductDTO | None:
        """Obtém produto por ID."""
        SessionContext.require_any_permission(
            Permission.PRODUCTION_READ,
            Permission.SALES_READ,
            Permission.INVENTORY_READ,
            Permission.COSTS_READ,
        )
        p = self.product_repo.get_by_id(product_id)
        return self._to_dto(p) if p else None

    def list_products(self, include_inactive: bool = False) -> list[ProductDTO]:
        """Lista todos os produtos."""
        SessionContext.require_any_permission(
            Permission.PRODUCTION_READ,
            Permission.SALES_READ,
            Permission.INVENTORY_READ,
            Permission.COSTS_READ,
        )
        products = self.product_repo.list_all(include_inactive=include_inactive)
        return [self._to_dto(p) for p in products]

    def search_products(self, query: str, active_only: bool = True) -> list[ProductDTO]:
        """Pesquisa produtos por nome, código ou categoria."""
        SessionContext.require_any_permission(
            Permission.PRODUCTION_READ,
            Permission.SALES_READ,
            Permission.INVENTORY_READ,
            Permission.COSTS_READ,
        )
        products = self.product_repo.search(query, active_only=active_only)
        return [self._to_dto(p) for p in products]

    def deactivate_product(self, product_id: str, *, expected_version: int | None = None) -> ProductDTO:
        """Inativa um produto preservando o histórico de entregas anteriores."""
        SessionContext.require_permission(Permission.PRODUCTION_WRITE)

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        with writing_turn(self.product_repo) as session:
            product = self.product_repo.get_by_id(product_id, fresh=True)
            refuse_if_changed(expected_version, product.version if product else None)
            if not product:
                raise EntityNotFoundError(f"Produto {product_id} não encontrado.")
            product.is_active = False
            product.mark_updated()

            updated = self.product_repo.update(product, commit=False)
            self.audit_repo.log(
                action=AuditAction.DEACTIVATE,
                entity_name="Product",
                entity_id=updated.id,
                user=operator_name,
                user_id=operator_id,
                session=session,
            )
        return self._to_dto(updated)
