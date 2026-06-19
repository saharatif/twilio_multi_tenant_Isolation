from sqlalchemy import text, String, ForeignKey
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Patient(Base):
    __tablename__ = "patients"

    id: Mapped[UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    # server_default means Postgres fills in tenant_id from the session
    # setting if the app omits it; WITH CHECK then guarantees it matches.
    tenant_id: Mapped[UUID] = mapped_column(
        UUID(as_uuid=True),
        server_default=text("app.current_tenant()"),
        nullable=False,
    )
    last_name: Mapped[str] = mapped_column(String, nullable=False)
    first_name: Mapped[str] = mapped_column(String, nullable=False)
    date_of_birth: Mapped[str] = mapped_column(String, nullable=True)


class Appointment(Base):
    __tablename__ = "appointments"

    id: Mapped[UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    tenant_id: Mapped[UUID] = mapped_column(
        UUID(as_uuid=True),
        server_default=text("app.current_tenant()"),
        nullable=False,
    )
    patient_id: Mapped[UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("patients.id"), nullable=False
    )
    scheduled_at: Mapped[str] = mapped_column(String, nullable=False)


# NOT tenant-scoped. Holds phone→tenant mapping only, no PHI.
# Must be readable before any tenant context exists.
class TenantDirectory(Base):
    __tablename__ = "tenant_directory"

    phone: Mapped[str] = mapped_column(String, primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
