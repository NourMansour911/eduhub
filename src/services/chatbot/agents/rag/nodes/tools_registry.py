
def get_default_tools_registry():
    return [
        {
            "name": "ask_in_specific_lecture_by_lecture_id",
            "desc": "Answers a question using vector search within a specific lecture.",
            "args": {"lecture_id": "str", "query": "str"},
            "returns": {"answer": "str"}
        },
        {
            "name": "ask_in_the_whole_course_by_course_id",
            "desc": "Answers a question using vector search across an entire course.",
            "args": {"course_id": "str", "query": "str"},
            "returns": {"answer": "str"}
        },
        {
            "name": "search_in_sessions_history",
            "desc": "Searches the student's past session history for answers.",
            "args": {"student_id": "$student_id", "query": "str"},
            "returns": {"answer": "str"}
        },
        {
            "name": "ask_in_legal_regulations",
            "desc": "Answers questions about legal and regulatory information.",
            "args": {"query": "str"},
            "returns": {"answer": "str"}
        },
        {
            "name": "get_lecture_id_by_lecture_name",
            "desc": "Finds the exact lecture_id for a given lecture name within a course.",
            "args": {"course_id": "str", "lecture_name": "str"},
            "returns": {"lecture_id": "str", "lecture_name": "str"}
        },
        {
            "name": "get_course_details_by_course_id",
            "desc": "Gets metadata and details for a course (e.g., doctor_name, hours, price).",
            "args": {"course_id": "str"},
            "returns": {"course_id": "str", "doctor_name": "str", "hours": "int", "price": "int"}
        },
        {
            "name": "get_lecture_summary_by_lecture_id",
            "desc": "Retrieves a summarized version of a lecture.",
            "args": {"lecture_id": "str"},
            "returns": {"summary": "str"}
        },
        {
            "name": "get_lecture_whole_content_by_lecture_id",
            "desc": "Retrieves the entire content of a lecture. Use only when the user explicitly requests an action on the complete lecture.",
            "args": {"lecture_id": "str"},
            "returns": {"lecture_content": "dict"}
        },
        {
            "name": "get_all_course_lectures_by_course_id",
            "desc": "Gets a list of all lectures in a course, ordered from oldest to newest.",
            "args": {"course_id": "str"},
            "returns": {"lectures": [{"id": "str", "title": "str"}]}
        },
        {
            "name": "dispatch_course_study_plan_workflow",
            "desc": "Starts an async background Temporal workflow that synthesizes a personalized day-by-day study plan across a full enrolled course. Use ONLY when the student asks for a multi-lecture or multi-day study schedule/plan.",
            "args": {
                "student_id": "$student_id",
                "session_id": "$session_id",
                "course_id": "str",
                "goal": "str",
                "days_available": "int (1..90)",
                "hours_per_day": "float | null"
            },
            "returns": {"workflow_id": "str", "task_type": "str", "status": "str", "course_id": "str", "message": "str"}
        },
        {
            "name": "dispatch_course_quiz_workflow",
            "desc": "Starts an async background Temporal workflow that generates a full multi-lecture mock exam or quiz (MCQ and/or Essay with model answers and citations). Use ONLY when the student asks for a quiz, test, or practice exam across lectures or a course.",
            "args": {
                "student_id": "$student_id",
                "session_id": "$session_id",
                "course_id": "str",
                "num_questions": "int (3..40)",
                "difficulty": "easy | medium | hard | mixed",
                "question_types": ["mcq", "essay"],
                "focus_topics": "str | null"
            },
            "returns": {"workflow_id": "str", "task_type": "str", "status": "str", "course_id": "str", "message": "str"}
        },
        {
            "name": "dispatch_weakness_remediation_workflow",
            "desc": "Starts an async background Temporal workflow that diagnoses the student's past questions/weaknesses in an enrolled course and builds a targeted revision pack. Use ONLY when the student asks to analyze what they struggle with or create a remediation/revision pack.",
            "args": {
                "student_id": "$student_id",
                "session_id": "$session_id",
                "course_id": "str",
                "focus_area": "str | null"
            },
            "returns": {"workflow_id": "str", "task_type": "str", "status": "str", "course_id": "str", "message": "str"}
        },
    ]