import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    db_manager.execute(
        """
        CREATE TABLE IF NOT EXISTS assistant_conversation (
            conversation_id  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id          UUID NOT NULL REFERENCES "user"(user_id) ON DELETE CASCADE,
            title            VARCHAR(64) NOT NULL DEFAULT '新對話',
            archived         BOOLEAN NOT NULL DEFAULT false,
            created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    db_manager.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_assistant_conversation_user
        ON assistant_conversation (user_id, updated_at DESC)
        """
    )
    db_manager.execute(
        """
        CREATE TABLE IF NOT EXISTS assistant_message (
            message_id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            conversation_id    UUID NOT NULL REFERENCES assistant_conversation(conversation_id) ON DELETE CASCADE,
            role               VARCHAR(16) NOT NULL CHECK (role IN ('user', 'assistant')),
            content            TEXT NOT NULL,
            tool_trace         JSONB NOT NULL DEFAULT '[]',
            model              VARCHAR(64),
            latency_ms         INTEGER,
            prompt_tokens      INTEGER,
            completion_tokens  INTEGER,
            feedback           SMALLINT CHECK (feedback IN (-1, 1)),
            feedback_note      TEXT,
            created_at         TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
        )
        """
    )
    db_manager.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_assistant_message_conversation
        ON assistant_message (conversation_id, created_at)
        """
    )
    print("assistant tables ready")


if __name__ == "__main__":
    main()
