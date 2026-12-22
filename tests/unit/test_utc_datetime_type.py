# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes unitários e de integração para o TypeDecorator UTCDateTime (COOPERA v0.8)."""

from datetime import UTC, datetime, timedelta, timezone

import pytest
from sqlalchemy import Column, Integer, create_engine, select
from sqlalchemy.exc import StatementError
from sqlalchemy.orm import declarative_base, sessionmaker

from coopera.infrastructure.database.models import UTCDateTime

BaseTest = declarative_base()


class TimestampTestModel(BaseTest):
    """Modelo auxiliar para testar o comportamento do UTCDateTime."""

    __tablename__ = "timestamp_test"

    id = Column(Integer, primary_key=True, autoincrement=True)
    ts = Column(UTCDateTime, nullable=False)


@pytest.fixture
def test_session():
    """Cria uma sessão em memória com SQLite para teste do UTCDateTime."""
    engine = create_engine("sqlite:///:memory:")
    BaseTest.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine)
    session = session_factory()
    yield session
    session.close()


def test_process_bind_param_accepts_aware_utc():
    """Verifica que datetimes aware em UTC são aceitos inalterados."""
    decorator = UTCDateTime()
    dt = datetime(2026, 10, 7, 12, 30, 45, 123456, tzinfo=UTC)
    result = decorator.process_bind_param(dt, None)

    assert result == dt
    assert result.tzinfo == UTC
    assert result.microsecond == 123456


def test_process_bind_param_converts_aware_with_offset():
    """Verifica que datetimes aware com offset (ex: Belém/Santarém -03:00) são convertidos para UTC."""
    decorator = UTCDateTime()
    belem_tz = timezone(timedelta(hours=-3))
    # 12:00 em Belém (-03:00) equivale a 15:00 em UTC
    dt_belem = datetime(2026, 10, 7, 12, 0, 0, 987654, tzinfo=belem_tz)
    result = decorator.process_bind_param(dt_belem, None)

    assert result.tzinfo == UTC
    assert result.hour == 15
    assert result.day == 7
    assert result.microsecond == 987654


def test_process_bind_param_rejects_naive_datetime():
    """Verifica que datetimes naive são estritamente rejeitados com ValueError informativo."""
    decorator = UTCDateTime()
    dt_naive = datetime(2026, 10, 7, 12, 0, 0, 0)  # sem tzinfo

    with pytest.raises(ValueError, match="UTCDateTime rejeita datetime naive"):
        decorator.process_bind_param(dt_naive, None)


def test_process_result_value_interprets_naive_from_sqlite_as_utc():
    """Verifica que datetimes naive retornados pelo SQLite recebem tzinfo=UTC sem alteração de valor."""
    decorator = UTCDateTime()
    # SQLite retorna strings convertidas pelo DBAPI para datetimes naive
    dt_from_sqlite = datetime(2026, 10, 7, 15, 0, 0, 123456)
    result = decorator.process_result_value(dt_from_sqlite, None)

    assert result.tzinfo == UTC
    assert result.year == 2026
    assert result.month == 10
    assert result.day == 7
    assert result.hour == 15
    assert result.minute == 0
    assert result.second == 0
    assert result.microsecond == 123456


def test_process_result_value_preserves_aware_and_converts_to_utc():
    """Verifica que se um datetime já for aware, o resultado é normalizado para UTC."""
    decorator = UTCDateTime()
    dt_aware = datetime(2026, 10, 7, 12, 0, 0, tzinfo=timezone(timedelta(hours=-3)))
    result = decorator.process_result_value(dt_aware, None)

    assert result.tzinfo == UTC
    assert result.hour == 15


def test_full_roundtrip_persistence_in_sqlite(test_session):
    """Verifica ciclo completo de inserção e consulta no SQLite, conferindo preservação e timezone aware."""
    original_tz = timezone(timedelta(hours=-4))  # Manaus / AMT
    original_dt = datetime(2026, 10, 7, 8, 15, 30, 654321, tzinfo=original_tz)

    row = TimestampTestModel(ts=original_dt)
    test_session.add(row)
    test_session.commit()

    test_session.expire_all()
    loaded = test_session.execute(select(TimestampTestModel).where(TimestampTestModel.id == row.id)).scalar_one()

    # O valor lido deve ser aware em UTC
    assert loaded.ts.tzinfo == UTC
    # 08:15 em -04:00 equivale a 12:15 em UTC
    assert loaded.ts.hour == 12
    assert loaded.ts.minute == 15
    assert loaded.ts.second == 30
    assert loaded.ts.microsecond == 654321
    # Equivalência temporal absoluta
    assert loaded.ts == original_dt


def test_persistence_rejects_naive_at_orm_flush(test_session):
    """Verifica que tentar persistir modelo com datetime naive levanta ValueError na hora do flush."""
    naive_dt = datetime(2026, 10, 7, 10, 0, 0)
    row = TimestampTestModel(ts=naive_dt)
    test_session.add(row)

    with pytest.raises((ValueError, StatementError), match="UTCDateTime rejeita datetime naive"):
        test_session.flush()
