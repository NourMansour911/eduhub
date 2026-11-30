from pydantic import BaseModel


class PersonaSummaryWorkflowInput(BaseModel):
    student_id: str
    session_id: str
    user_query: str
    batch_history_str: str
    current_persona: str
    current_summary: str
    run_persona: bool
    run_summary: bool
