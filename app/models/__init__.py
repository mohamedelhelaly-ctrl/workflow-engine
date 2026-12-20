# Import every model so Base.metadata knows all tables (Alembic autogenerate relies on it).
from app.models.history import History
from app.models.human_task import HumanTask
from app.models.instance import Instance
from app.models.process_definition import ProcessDefinition
from app.models.work_item import WorkItem

__all__ = ["History", "HumanTask", "Instance", "ProcessDefinition", "WorkItem"]
