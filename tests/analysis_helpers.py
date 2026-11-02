def analyze_and_add(client):
    """Organize, then say yes to every task it proposes, as a person does on the Organize page."""
    response = client.post("/api/analyze")
    ids = [task["id"] for group in client.get("/api/proposals").json() for task in group["tasks"]]
    if ids:
        client.post("/api/proposals/accept", json={"task_ids": ids})
    return response
