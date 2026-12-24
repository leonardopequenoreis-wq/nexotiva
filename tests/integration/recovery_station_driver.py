# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Driver de estação para ensaios multiprocesso de recuperação (somente dados sintéticos).

Cada chamada é um processo novo do sistema operacional com diretório de dados, banco SQLite,
identidade de dispositivo e keystore DPAPI próprios. Usa os serviços de produção (migrações,
login, backup, restauração, pacotes autenticados, adesão por código). Nenhuma etapa de
pareamento é simulada: a estação nova adere com o pacote e o código de uso único, e as chaves do
canal derivadas do código são gravadas no keystore DPAPI real de cada processo.

Uso: ``python recovery_station_driver.py <comando> <arquivo-args.json>``.
O resultado é impresso numa linha ``RESULT <json>``.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict
from pathlib import Path


def _assert_disposable_environment() -> None:
    """Recusa executar fora da âncora descartável do teste (nunca toca a base de produção)."""
    anchor = os.environ.get("COOPERA_TEST_ANCHOR")
    data_dir = os.environ.get("COOPERA_DATA_DIR")
    db_path = os.environ.get("COOPERA_DB_PATH")
    if not anchor or not data_dir or not db_path or not os.environ.get("COOPERA_DEVICE_ID"):
        raise SystemExit("DRIVER_REFUSED: ambiente de teste descartável não declarado.")
    root = Path(anchor).resolve()
    for value in (data_dir, db_path):
        if not Path(value).resolve().is_relative_to(root):
            raise SystemExit("DRIVER_REFUSED: caminho fora da âncora descartável.")
    local = os.environ.get("LOCALAPPDATA")
    if local and Path(db_path).resolve().is_relative_to(Path(local).resolve() / "COOPERA"):
        raise SystemExit("DRIVER_REFUSED: caminho de produção.")


def _login(args: dict) -> None:
    from coopera.application.auth_service import AuthService

    AuthService().login(args["username"], args["password"])


def _error(exc: Exception) -> dict:
    from coopera.application.sync.refusal_messages import describe_sync_refusal

    return {"error": type(exc).__name__, "message": str(exc), "user_message": describe_sync_refusal(exc)}


def cmd_init(args: dict) -> dict:
    from coopera.application.auth_service import AuthService
    from coopera.application.bootstrap import initialize_database_schema

    initialize_database_schema()
    AuthService().bootstrap_first_admin(
        full_name="Administração sintética", username=args["username"], password=args["password"]
    )
    return {"ok": True}


def cmd_activate_hub(args: dict) -> dict:
    from coopera.application.sync.management_service import SyncManagementService

    return {"generation_id": SyncManagementService().activate_local_generation()}


def cmd_join_export(args: dict) -> dict:
    """Estação principal: prepara o pacote de adesão (o código vai só para o ensaio)."""
    from coopera.application.sync.management_service import SyncManagementService

    try:
        result = SyncManagementService().export_join_package(
            spoke_device_id=args["spoke_id"], spoke_device_name=args["spoke_name"],
            output_path=args["output"], hub_device_name=args["hub_name"],
            replace_unused_join=bool(args.get("replace_unused_join")),
        )
    except Exception as exc:  # noqa: BLE001 - o ensaio registra a recusa
        return _error(exc)
    return {"join_id": result.join_id, "path": result.package_path, "code": result.join_code,
            "entities": result.entities_count, "frontiers": dict(result.origin_frontiers)}


def cmd_join_import(args: dict) -> dict:
    from coopera.application.sync.management_service import SyncManagementService

    try:
        return asdict(SyncManagementService().import_join_package(
            package_path=args["package"], join_code=args["code"],
            replace_local_data=bool(args.get("replace_local_data")),
            backup_dir=args.get("backup_dir"), report_path=args.get("report_path"),
        ))
    except Exception as exc:  # noqa: BLE001 - o ensaio registra a recusa
        return _error(exc)


def cmd_revoke(args: dict) -> dict:
    from coopera.application.sync.management_service import SyncManagementService

    try:
        return asdict(SyncManagementService().revoke_peer(peer_id=args["peer_id"], reason=args["reason"]))
    except Exception as exc:  # noqa: BLE001 - o ensaio registra a recusa
        return _error(exc)


def cmd_member(args: dict) -> dict:
    from coopera.application.dtos import MemberCreateDTO
    from coopera.application.member_service import MemberService

    try:
        return {"id": MemberService().create_member(MemberCreateDTO(name=args["name"])).id}
    except Exception as exc:  # noqa: BLE001 - o ensaio registra a recusa
        return _error(exc)


def cmd_product(args: dict) -> dict:
    from coopera.application.dtos import ProductCreateDTO
    from coopera.application.product_service import ProductService

    try:
        return {"id": ProductService().create_product(ProductCreateDTO(name=args["name"], default_unit="kg")).id}
    except Exception as exc:  # noqa: BLE001 - o ensaio registra a recusa
        return _error(exc)


def cmd_buyer(args: dict) -> dict:
    from coopera.application.buyer_service import BuyerService
    from coopera.application.dtos import BuyerCreateDTO
    from coopera.domain.value_objects import BuyerType

    try:
        return {"id": BuyerService().create_buyer(BuyerCreateDTO(name=args["name"], buyer_type=BuyerType.MERCADO)).id}
    except Exception as exc:  # noqa: BLE001
        return _error(exc)


def cmd_stock_entry(args: dict) -> dict:
    from datetime import date
    from decimal import Decimal

    from coopera.application.dtos import InventoryMovementCreateDTO
    from coopera.application.inventory_service import InventoryService
    from coopera.domain.value_objects import MovementType

    try:
        movement = InventoryService().register_movement(InventoryMovementCreateDTO(
            product_id=args["product_id"], movement_type=MovementType.ENTRY_INVENTORY_ADJUSTMENT,
            quantity=Decimal(args["quantity"]), unit="kg", notes="Ajuste sintético do ensaio",
            movement_date=date.fromisoformat(args["date"]) if args.get("date") else None,
        ))
        return {"id": movement.id}
    except Exception as exc:  # noqa: BLE001
        return _error(exc)


def cmd_sale(args: dict) -> dict:
    from datetime import date
    from decimal import Decimal

    from coopera.application.dtos import SaleCreateDTO, SaleItemCreateDTO
    from coopera.application.sale_service import SaleService

    try:
        sale = SaleService().create_sale(SaleCreateDTO(
            buyer_id=args["buyer_id"], sale_date=date.fromisoformat(args["date"]),
            items=[SaleItemCreateDTO(product_id=item["product_id"], quantity=Decimal(item["quantity"]),
                                     unit="kg", unit_price=Decimal(item["unit_price"]))
                   for item in args["items"]],
        ))
        return {"id": sale.id, "total": str(sale.total_amount)}
    except Exception as exc:  # noqa: BLE001
        return _error(exc)


def cmd_receiving(args: dict) -> dict:
    """Entrega de produção: origem, proposta pesada e conferência com quantidade aceita."""
    from datetime import date
    from decimal import Decimal
    from uuid import uuid4

    from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
    from coopera.application.receiving_service import ReceivingService

    service = ReceivingService()
    try:
        origin = service.create_origin(args["member_id"], args["origin"])
        pending = service.submit_proposal(ReceivingProposalDTO(
            command_id=str(uuid4()), receipt_id=str(uuid4()), member_id=args["member_id"],
            origin_id=origin.id, product_id=args["product_id"], unit="kg", measurement_mode="WEIGHED",
            occurred_on=date.fromisoformat(args["date"]),
            gross_quantity=Decimal(args["gross"]), tare_quantity=Decimal(args["tare"]),
            # Os ensaios usam datas fixas; desde a D-07 uma data com mais de 30 dias exige motivo.
            notes=args.get("notes", "Ensaio sintético com data fixa"),
        ))
        decided = service.confirm(ReceivingDecisionDTO(
            pending.id, str(uuid4()), pending.version, Decimal(args["accepted"]), args.get("reason", ""),
        ))
        return {"id": decided.id, "status": str(decided.status), "accepted": str(decided.accepted_quantity)}
    except Exception as exc:  # noqa: BLE001
        return _error(exc)


def cmd_cancel_sale(args: dict) -> dict:
    from coopera.application.sale_service import SaleService

    try:
        sale = SaleService().cancel_sale(args["sale_id"])
        return {"id": sale.id, "status": str(sale.status)}
    except Exception as exc:  # noqa: BLE001 - o ensaio registra a recusa
        return _error(exc)


def cmd_rewrite_sale_wire_date(args: dict) -> dict:
    """Simula uma estação de outra implementação (por exemplo, o futuro aplicativo de campo) que
    escreve a data da venda com horário e fuso.

    O Nexotiva sempre envia a meia-noite UTC; para ensaiar o recebimento de "05/12 às 23:00 em
    Belém", reescreve só o evento de criação da venda no diário local e recalcula, como essa estação
    faria, a impressão do estado (JCS SHA-256), a impressão do evento e o cabeçote da venda.
    """
    import hashlib
    import json as _json

    from sqlalchemy import select

    from coopera.application.sync.contracts import compute_event_fingerprint_v1, jcs_canonical_bytes
    from coopera.infrastructure.database.connection import get_session_factory
    from coopera.infrastructure.database.models import SyncEntityHeadModel, SyncEventModel

    with get_session_factory()() as session:
        event = session.scalars(select(SyncEventModel).where(
            SyncEventModel.entity_id == args["sale_id"], SyncEventModel.operation == "CREATE",
        )).one()
        head = session.scalars(select(SyncEntityHeadModel).where(
            SyncEntityHeadModel.entity_id == event.entity_id, SyncEntityHeadModel.event_id == event.event_id,
        )).one()
        payload = _json.loads(event.payload_json)
        before = payload["sale_date"]
        payload["sale_date"] = args["value"]
        canonical = jcs_canonical_bytes(payload)
        state_hash = hashlib.sha256(canonical).hexdigest()
        event.payload_json = canonical.decode("utf-8")
        event.new_state_hash = state_hash
        event.event_fingerprint = compute_event_fingerprint_v1(
            event_id=event.event_id, protocol_version=event.protocol_version,
            sync_generation_id=event.sync_generation_id, origin_device_id=event.origin_device_id,
            sequence=event.sequence, entity_type=event.entity_type, entity_id=event.entity_id,
            operation=event.operation, base_version=event.base_version, new_version=event.new_version,
            base_state_hash=event.base_state_hash, new_state_hash=state_hash, payload=payload,
            created_at_utc=event.created_at_utc, resolution_metadata_json=event.resolution_metadata_json,
        )
        # ``keep_origin_head`` (incremento 72): a estação de outra implementação guarda o registro no
        # formato dela, e o cabeçote dela confere com ele; só o que sai no pacote muda. Sem a opção, o
        # cabeçote local passa a divergir do registro e a própria origem não consegue mais alterá-lo.
        if not args.get("keep_origin_head"):
            head.state_hash = state_hash
        session.commit()
    return {"before": before, "after": args["value"], "state_hash": state_hash}


def cmd_head_matches(args: dict) -> dict:
    """Impressão do estado guardado (como a mutação local calcula) contra o cabeçote causal."""
    import hashlib

    from sqlalchemy import select

    from coopera.application.sync.activation_service import extract_entity_dict
    from coopera.application.sync.contracts import jcs_canonical_bytes
    from coopera.application.sync.projections import project_sync_payload
    from coopera.infrastructure.database.connection import get_session_factory
    from coopera.infrastructure.database.models import SaleModel, SyncEntityHeadModel

    with get_session_factory()() as session:
        row = session.get(SaleModel, args["sale_id"])
        head = session.scalars(select(SyncEntityHeadModel).where(
            SyncEntityHeadModel.entity_id == args["sale_id"])).one()
        projected = project_sync_payload("Sale", extract_entity_dict(row))
        row_hash = hashlib.sha256(jcs_canonical_bytes(projected)).hexdigest()
    return {"row_hash": row_hash, "head_hash": head.state_hash, "matches": row_hash == head.state_hash,
            "projected_sale_date": projected.get("sale_date")}


def cmd_inbox_rejections(args: dict) -> dict:
    """Lançamentos recebidos e recusados: código e motivo."""
    from sqlalchemy import select

    from coopera.infrastructure.database.connection import get_session_factory
    from coopera.infrastructure.database.models import SyncInboxEventModel

    with get_session_factory()() as session:
        rows = session.execute(select(
            SyncInboxEventModel.entity_type, SyncInboxEventModel.entity_id, SyncInboxEventModel.rejection_code,
            SyncInboxEventModel.rejection_reason,
        ).where(SyncInboxEventModel.status == "REJECTED")).all()
    return {"rejected": [{"entity_type": t, "entity_id": i, "code": c, "reason": r} for t, i, c, r in rows]}


def cmd_pending_reasons(args: dict) -> dict:
    """O que a tela de sincronização mostra em "Por que espera" para cada pendência (incremento 69)."""
    from coopera.application.sync.management_service import SyncManagementService
    from coopera.presentation.views.sync_view import SyncView

    service = SyncManagementService()
    names = {peer.peer_id: peer.device_name for peer in service.list_peers()}
    return {"pending": [{**asdict(p), "short": SyncView.pending_reason_short(p),
                         "text": SyncView.explain_pending(p, names)}
                        for p in service.list_pending_dependency_events()]}


def cmd_discard_pending(args: dict) -> dict:
    """Descarte explícito e auditado de lançamentos à espera (o mesmo serviço do botão da tela de
    sincronização), com o motivo informado; devolve o que foi descartado e se o recebimento retomou."""
    from coopera.application.sync.management_service import SyncManagementService

    service = SyncManagementService()
    try:
        discarded = []
        for _ in range(20):  # a retomada pode parar no próximo lançamento que dependia do recusado
            pending_now = service.list_pending_dependency_events()
            if not pending_now:
                break
            pending = pending_now[0]
            summary = service.reject_pending_dependency_event(pending.event_id, reason=args["reason"])
            discarded.append({"entity_type": pending.entity_type, "entity_id": pending.entity_id,
                              "resumed": summary.resumed, "applied": summary.applied_count})
    except Exception as exc:  # noqa: BLE001 - o ensaio registra a recusa
        return _error(exc)
    return {"discarded": discarded}


def cmd_discard_waiting(args: dict) -> dict:
    """Um só pedido, como o botão da tela (incremento 75): descarta todas as pendências que esperam o
    registro recusado ``refused_id``, com o motivo informado."""
    from coopera.application.sync.management_service import SyncManagementService

    try:
        discarded = SyncManagementService().reject_pending_waiting_on(args["refused_id"], reason=args["reason"])
    except Exception as exc:  # noqa: BLE001 - o ensaio registra a recusa
        return _error(exc)
    return {"discarded": [{"entity_type": d.entity_type, "entity_id": d.entity_id, "operation": d.operation,
                           "resumed": d.resumed} for d in discarded]}


def cmd_sales(args: dict) -> dict:
    """Como a estação vê as vendas: data da tela, valor guardado e filtros por dia."""
    from datetime import date, timedelta

    from sqlalchemy import select

    from coopera.application.sale_service import SaleService
    from coopera.infrastructure.database.connection import get_session_factory
    from coopera.infrastructure.database.models import SaleModel

    service = SaleService()
    day = date.fromisoformat(args["day"])
    with get_session_factory()() as session:
        stored = {sale_id: str(value) for sale_id, value in session.execute(select(SaleModel.id, SaleModel.sale_date))}
    return {
        "sales": {sale.id: {"date": sale.sale_date.isoformat(), "text": sale.formatted_date,
                            "status": str(sale.status), "stored": stored.get(sale.id)}
                  for sale in service.list_sales(include_cancelled=True)},
        "on_day": sorted(sale.id for sale in service.list_sales_by_date_range(day, day)),
        "on_next_day": sorted(sale.id for sale in service.list_sales_by_date_range(day + timedelta(days=1),
                                                                                    day + timedelta(days=1))),
    }


def cmd_reverse_receiving(args: dict) -> dict:
    from uuid import uuid4

    from coopera.application.receiving_service import ReceivingService

    service = ReceivingService()
    try:
        current = service.get(args["receipt_id"])
        reversed_ = service.reverse(current.id, str(uuid4()), current.version, args["reason"])
        return {"id": reversed_.id, "status": str(reversed_.status)}
    except Exception as exc:  # noqa: BLE001
        return _error(exc)


def cmd_business(args: dict) -> dict:
    """Retrato comercial comparável entre estações (valores ``Decimal`` como texto exato)."""
    from coopera.application.inventory_service import InventoryService
    from coopera.application.receiving_service import ReceivingService
    from coopera.application.sale_service import SaleService

    sales = sorted(
        [sale.id, sale.buyer_name, str(sale.sale_date), str(sale.total_amount), str(sale.status),
         sorted([item.product_name, str(item.quantity), str(item.unit_price), str(item.subtotal)]
                for item in sale.items)]
        for sale in SaleService().list_sales(include_cancelled=True)
    )
    stock = sorted([row.product_name, str(row.balance), str(row.total_entries), str(row.total_exits)]
                   for row in InventoryService().get_stock_position())
    receipts = sorted([row.id, row.member_name, row.origin_description, row.product_name, str(row.status),
                       str(row.net_quantity), str(row.accepted_quantity)]
                      for row in ReceivingService().list_receipts())
    movements = sorted([row.id, row.product_name, str(row.movement_type), str(row.quantity),
                        row.reference_type, row.reference_id]
                       for row in InventoryService().list_movements())
    return {"sales": sales, "stock": stock, "receipts": receipts, "movements": movements}


def cmd_export_batch(args: dict) -> dict:
    from coopera.application.sync.management_service import SyncManagementService

    try:
        result = SyncManagementService().export_peer_package(peer_id=args["peer_id"], output_path=args["output"])
        return {"events_count": result.events_count}
    except Exception as exc:  # noqa: BLE001
        return _error(exc)


def cmd_import_batch(args: dict) -> dict:
    from coopera.application.sync.management_service import SyncManagementService

    try:
        result = SyncManagementService().import_peer_package(
            peer_id=args["peer_id"], package_path=args["package"], ack_output_path=args["ack"]
        )
    except Exception as exc:  # noqa: BLE001 - o ensaio registra a recusa
        return _error(exc)
    return {"applied": result.applied_count, "conflicts": result.conflict_count, "rejected": result.rejected_count}


def cmd_import_ack(args: dict) -> dict:
    from coopera.application.sync.management_service import SyncManagementService

    result = SyncManagementService().import_ack_package(peer_id=args["peer_id"], package_path=args["package"])
    return {"acknowledged": result.events_count}


def cmd_backup(args: dict) -> dict:
    from coopera.application.backup_service import BackupService

    return {"path": str(BackupService().create_backup(destination_dir=args["destination"]).file_path)}


def cmd_restore(args: dict) -> dict:
    from coopera.application.restore_coordinator import RestoreCoordinator

    return {"success": bool(RestoreCoordinator().restore_backup(args["path"]).success)}


def cmd_challenge(args: dict) -> dict:
    from coopera.application.sync.management_service import SyncManagementService

    return asdict(SyncManagementService().export_recovery_challenge(peer_id=args["peer_id"], output_path=args["output"]))


def cmd_respond(args: dict) -> dict:
    from coopera.application.sync.management_service import SyncManagementService

    try:
        path = SyncManagementService().respond_recovery_challenge(
            peer_id=args["peer_id"], challenge_path=args["challenge"], output_path=args["output"]
        )
        return {"path": str(path)}
    except Exception as exc:  # noqa: BLE001
        return _error(exc)


def cmd_evidence(args: dict) -> dict:
    from coopera.application.sync.management_service import SyncManagementService

    return {"path": str(SyncManagementService().export_recovery_evidence(peer_id=args["peer_id"], output_path=args["output"]))}


def cmd_compare(args: dict) -> dict:
    from coopera.application.sync.management_service import SyncManagementService

    try:
        result = SyncManagementService().compare_recovery_package(peer_id=args["peer_id"], package_path=args["package"])
    except Exception as exc:  # noqa: BLE001
        return _error(exc)
    return dict(asdict(result), sequence_reuse_risk=result.sequence_reuse_risk)


def cmd_inventory(args: dict) -> dict:
    from coopera.application.sync.management_service import SyncManagementService

    return asdict(SyncManagementService().get_recovery_inventory())


def cmd_send_events(args: dict) -> dict:
    from coopera.application.sync.management_service import SyncManagementService

    try:
        path = SyncManagementService().respond_recovery_events(
            peer_id=args["peer_id"], challenge_path=args["challenge"], output_path=args["output"]
        )
        return {"path": str(path)}
    except Exception as exc:  # noqa: BLE001
        return _error(exc)


def cmd_quarantine(args: dict) -> dict:
    from coopera.application.sync.management_service import SyncManagementService

    try:
        result = SyncManagementService().quarantine_recovery_events(
            peer_id=args["peer_id"], package_path=args["package"]
        )
    except Exception as exc:  # noqa: BLE001
        return _error(exc)
    return asdict(result)


def cmd_apply_quarantine(args: dict) -> dict:
    from coopera.application.sync.management_service import SyncManagementService

    try:
        return asdict(SyncManagementService().apply_recovery_quarantine(
            exclude_divergent=bool(args.get("exclude_divergent"))))
    except Exception as exc:  # noqa: BLE001
        return _error(exc)


def cmd_release(args: dict) -> dict:
    from coopera.application.sync.management_service import SyncManagementService

    try:
        return asdict(SyncManagementService().release_recovered_generation(
            confirmed_peer_ids=tuple(args["peers"]), no_peer_declaration=args.get("declaration"),
        ))
    except Exception as exc:  # noqa: BLE001
        return _error(exc)


def cmd_rotate(args: dict) -> dict:
    """Recomeço em nova geração depois de divergência (decisão de 4/12/2026, "Nova geração")."""
    from coopera.application.sync.management_service import SyncManagementService

    try:
        return asdict(SyncManagementService().rotate_generation_after_divergence(
            reason=args["reason"], report_path=args["report"]))
    except Exception as exc:  # noqa: BLE001 - o ensaio registra a recusa
        return _error(exc)


CRASH_EXIT_CODE = 70


def cmd_rotate_crash(args: dict) -> dict:
    """Recomeço com o processo morto (``os._exit``, sem limpeza nem rollback) num ponto escolhido.

    ``after_report``: planilha já gravada, banco ainda sem nenhuma mudança.
    ``before_commit``: geração nova já escrita na transação, ainda não confirmada.
    ``after_commit``: transação confirmada, antes de devolver o resultado à tela.
    """
    from sqlalchemy.orm import Session

    import coopera.application.sync.management_service as ms

    point = args["point"]
    state = {"report_written": False}
    original_write, original_rotate, original_commit = ms.write_discarded_report, ms.rotate_generation, Session.commit

    def write_then_maybe_die(*a, **kw):
        written = original_write(*a, **kw)
        state["report_written"] = True
        if point == "after_report":
            os._exit(CRASH_EXIT_CODE)
        return written

    def rotate_then_maybe_die(*a, **kw):
        result = original_rotate(*a, **kw)
        if point == "before_commit":
            os._exit(CRASH_EXIT_CODE)
        return result

    def commit_then_maybe_die(self, *a, **kw):
        original_commit(self, *a, **kw)
        if point == "after_commit" and state["report_written"]:
            os._exit(CRASH_EXIT_CODE)

    ms.write_discarded_report, ms.rotate_generation = write_then_maybe_die, rotate_then_maybe_die
    Session.commit = commit_then_maybe_die
    try:
        return {"no_crash": True, **cmd_rotate(args)}
    finally:
        ms.write_discarded_report, ms.rotate_generation, Session.commit = (
            original_write, original_rotate, original_commit)


def cmd_join_crash(args: dict) -> dict:
    """Readesão com troca dos dados com o processo morto (``os._exit``) num ponto escolhido.

    ``after_backup``: backup conferido, nada trocado.
    ``after_report``: planilha do que só esta estação tinha já gravada, dados ainda intactos.
    ``before_commit``: dados apagados e retrato adotado na transação, ainda não confirmada.
    ``after_commit``: transação confirmada, antes de devolver o resultado à tela.
    """
    from sqlalchemy.orm import Session

    import coopera.application.sync.generation_rotation as gr
    import coopera.application.sync.management_service as ms
    import coopera.application.sync.spoke_join as sj

    point = args["point"]
    state = {"replaced": False}
    service = ms.SyncManagementService
    original_backup = service.__dict__["_backup_before_rejoin"]
    original_write, original_accept = gr.write_csv_report, sj.SpokeJoinImporter.accept_replacing
    original_commit = Session.commit

    def backup_then_maybe_die(*a, **kw):
        path = original_backup.__func__(*a, **kw)
        if point == "after_backup":
            os._exit(CRASH_EXIT_CODE)
        return path

    def write_then_maybe_die(*a, **kw):
        written = original_write(*a, **kw)
        if point == "after_report":
            os._exit(CRASH_EXIT_CODE)
        return written

    def accept_then_maybe_die(self, *a, **kw):
        result = original_accept(self, *a, **kw)
        state["replaced"] = True
        if point == "before_commit":
            os._exit(CRASH_EXIT_CODE)
        return result

    def commit_then_maybe_die(self, *a, **kw):
        original_commit(self, *a, **kw)
        if point == "after_commit" and state["replaced"]:
            os._exit(CRASH_EXIT_CODE)

    service._backup_before_rejoin = staticmethod(backup_then_maybe_die)
    gr.write_csv_report = write_then_maybe_die
    sj.SpokeJoinImporter.accept_replacing = accept_then_maybe_die
    Session.commit = commit_then_maybe_die
    try:
        return {"no_crash": True, **cmd_join_import({**args, "replace_local_data": True})}
    finally:
        service._backup_before_rejoin = original_backup
        gr.write_csv_report, sj.SpokeJoinImporter.accept_replacing = original_write, original_accept
        Session.commit = original_commit


def cmd_join_export_crash(args: dict) -> dict:
    """Estação principal: preparação do pacote de adesão com o processo morto (``os._exit``).

    ``after_package``: pacote gravado, chaves ainda não guardadas, nada confirmado.
    ``before_commit``: chaves guardadas e pareamento na transação, ainda não confirmada.
    ``after_commit``: transação confirmada, antes de a tela receber o código.
    """
    from sqlalchemy.orm import Session

    import coopera.application.sync.spoke_join as sj

    point = args["point"]
    state = {"issued": False}
    original_write, original_issue = sj._write_zip, sj.SpokeJoinExporter.issue
    original_commit = Session.commit

    def write_then_maybe_die(*a, **kw):
        dest = original_write(*a, **kw)
        if point == "after_package":
            os._exit(CRASH_EXIT_CODE)
        return dest

    def issue_then_maybe_die(self, *a, **kw):
        result = original_issue(self, *a, **kw)
        state["issued"] = True
        if point == "before_commit":
            os._exit(CRASH_EXIT_CODE)
        return result

    def commit_then_maybe_die(self, *a, **kw):
        original_commit(self, *a, **kw)
        if point == "after_commit" and state["issued"]:
            os._exit(CRASH_EXIT_CODE)

    sj._write_zip = write_then_maybe_die
    sj.SpokeJoinExporter.issue = issue_then_maybe_die
    Session.commit = commit_then_maybe_die
    try:
        return {"no_crash": True, **cmd_join_export(args)}
    finally:
        sj._write_zip, sj.SpokeJoinExporter.issue = original_write, original_issue
        Session.commit = original_commit


def cmd_keys(args: dict) -> dict:
    """Arquivos de chave de canal no keystore desta estação e referências usadas pelos pareamentos.

    ``digests``: SHA-256 de cada par de chaves (nunca as chaves), para comparar arquivos.
    """
    import hashlib

    from sqlalchemy import select

    from coopera.application.sync.keystore import get_default_channel_keystore
    from coopera.config import config
    from coopera.infrastructure.database.connection import get_session_factory
    from coopera.infrastructure.database.models import SyncPairingModel

    folder = Path(config.data_dir) / "keystore"
    with get_session_factory()() as session:
        pairings = [
            {"peer_id": row.peer_id, "status": row.status, "generation_id": row.sync_generation_id,
             "key_ref": row.channel_key_ref}
            for row in session.scalars(select(SyncPairingModel))
        ]
    keystore = get_default_channel_keystore(folder)
    files = sorted(p.name for p in folder.glob("channel_key_*.dpapi"))
    digests = {}
    for name in files:
        keys = keystore.load_channel_keys(name[: -len(".dpapi")])
        digests[name] = hashlib.sha256(keys[0] + keys[1]).hexdigest() if keys else None
    return {"files": files, "pairings": pairings, "digests": digests}


def cmd_needs_replacement(args: dict) -> dict:
    from coopera.application.sync.management_service import SyncManagementService

    return {"needs_replacement": SyncManagementService().join_needs_data_replacement()}


def cmd_coverage(args: dict) -> dict:
    from coopera.application.sync.management_service import SyncManagementService

    return asdict(SyncManagementService().get_recovery_coverage())


def cmd_readiness(args: dict) -> dict:
    from coopera.application.sync.management_service import SyncManagementService

    return asdict(SyncManagementService().get_recovery_readiness())


def cmd_status(args: dict) -> dict:
    from sqlalchemy import func, select

    from coopera.application.member_service import MemberService
    from coopera.config import config
    from coopera.infrastructure.database.connection import get_session_factory
    from coopera.infrastructure.database.models import (
        SyncDatasetMetadataModel,
        SyncEventModel,
        SyncGenerationModel,
        SyncInboxEventModel,
        SyncSequenceCounterModel,
    )

    with get_session_factory()() as session:
        meta = session.get(SyncDatasetMetadataModel, 1)
        generation = session.get(SyncGenerationModel, meta.current_generation_id) if meta else None
        counter = session.scalar(select(SyncSequenceCounterModel.last_sequence).where(
            SyncSequenceCounterModel.origin_device_id == config.sync.device_id,
            SyncSequenceCounterModel.sync_generation_id == (meta.current_generation_id if meta else None),
        ))
        journal = session.scalar(select(func.count(SyncEventModel.event_id)).where(
            SyncEventModel.origin_device_id == config.sync.device_id, SyncEventModel.protocol_version == 1,
        ))
        inbox = dict(session.execute(
            select(SyncInboxEventModel.status, func.count()).group_by(SyncInboxEventModel.status)
        ).all())
    return {
        "device_id": config.sync.device_id,
        "dataset_id": meta.dataset_id if meta else None,
        "generation_id": generation.generation_id if generation else None,
        "generation_status": generation.status if generation else None,
        "local_counter": counter,
        "local_journal_count": journal,
        "inbox": inbox,
        "members": sorted(m.name for m in MemberService().list_members()),
    }


COMMANDS = {name[4:]: func for name, func in globals().items() if name.startswith("cmd_")}


def main() -> int:
    _assert_disposable_environment()
    command, args_path = sys.argv[1], Path(sys.argv[2])
    args = json.loads(args_path.read_text(encoding="utf-8"))
    if command not in COMMANDS:
        raise SystemExit(f"DRIVER_REFUSED: comando desconhecido {command!r}.")
    if command != "init":
        _login(args)
    result = COMMANDS[command](args)
    # JSON em ASCII: independe da página de código do console do Windows.
    print("RESULT " + json.dumps(result, default=str), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
