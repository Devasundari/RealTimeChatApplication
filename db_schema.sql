-- =============================================
-- CHAT APPLICATION DATABASE SCHEMA
-- PostgreSQL
-- =============================================

-- =============================================
-- USERS TABLE (Custom User Model)
-- =============================================
CREATE TABLE users (
    id SERIAL PRIMARY KEY,
    password VARCHAR(128) NOT NULL,
    last_login TIMESTAMP WITH TIME ZONE,
    is_superuser BOOLEAN NOT NULL DEFAULT FALSE,
    username VARCHAR(150) UNIQUE NOT NULL,
    first_name VARCHAR(150),
    last_name VARCHAR(150),
    email VARCHAR(254) UNIQUE NOT NULL,
    is_staff BOOLEAN NOT NULL DEFAULT FALSE,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    date_joined TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    avatar VARCHAR(100),
    is_online BOOLEAN NOT NULL DEFAULT FALSE,
    last_seen TIMESTAMP WITH TIME ZONE
);

CREATE INDEX idx_users_email ON users(email);
CREATE INDEX idx_users_username ON users(username);

-- =============================================
-- CONVERSATIONS TABLE
-- =============================================
CREATE TABLE conversations (
    id SERIAL PRIMARY KEY,
    name VARCHAR(255),
    type VARCHAR(10) NOT NULL DEFAULT 'direct',  -- 'direct' or 'group'
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    
    CONSTRAINT chk_conversation_type CHECK (type IN ('direct', 'group'))
);

CREATE INDEX idx_conversations_updated_at ON conversations(updated_at DESC);

-- =============================================
-- CONVERSATION PARTICIPANTS (Many-to-Many)
-- =============================================
CREATE TABLE conversation_participants (
    id SERIAL PRIMARY KEY,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    joined_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    is_admin BOOLEAN NOT NULL DEFAULT FALSE,
    is_muted BOOLEAN NOT NULL DEFAULT FALSE,
    last_read_at TIMESTAMP WITH TIME ZONE,
    
    CONSTRAINT unique_conversation_participant UNIQUE (conversation_id, user_id)
);

CREATE INDEX idx_conv_participants_conversation ON conversation_participants(conversation_id);
CREATE INDEX idx_conv_participants_user ON conversation_participants(user_id);

-- =============================================
-- MESSAGES TABLE
-- =============================================
CREATE TABLE messages (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    sender_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    content TEXT,
    message_type VARCHAR(10) NOT NULL DEFAULT 'text',  -- 'text', 'image', 'file', 'system'
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    is_edited BOOLEAN NOT NULL DEFAULT FALSE,
    is_deleted BOOLEAN NOT NULL DEFAULT FALSE,
    reply_to_id UUID REFERENCES messages(id) ON DELETE SET NULL,
    
    CONSTRAINT chk_message_type CHECK (message_type IN ('text', 'image', 'file', 'system'))
);

CREATE INDEX idx_messages_conversation ON messages(conversation_id);
CREATE INDEX idx_messages_sender ON messages(sender_id);
CREATE INDEX idx_messages_created_at ON messages(created_at);
CREATE INDEX idx_messages_reply_to ON messages(reply_to_id);

-- =============================================
-- MESSAGE ATTACHMENTS TABLE
-- =============================================
CREATE TABLE message_attachments (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    message_id UUID NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    file VARCHAR(255) NOT NULL,
    file_name VARCHAR(255) NOT NULL,
    file_size INTEGER NOT NULL,
    file_type VARCHAR(100) NOT NULL,
    attachment_type VARCHAR(20) NOT NULL DEFAULT 'other',  -- 'image', 'video', 'audio', 'document', 'other'
    thumbnail VARCHAR(100),
    width INTEGER,
    height INTEGER,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    
    CONSTRAINT chk_attachment_type CHECK (attachment_type IN ('image', 'video', 'audio', 'document', 'other'))
);

CREATE INDEX idx_attachments_message ON message_attachments(message_id);

-- =============================================
-- MESSAGE READ RECEIPTS TABLE
-- =============================================
CREATE TABLE message_read_receipts (
    id SERIAL PRIMARY KEY,
    message_id UUID NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    read_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    
    CONSTRAINT unique_message_read_receipt UNIQUE (message_id, user_id)
);

CREATE INDEX idx_read_receipts_message ON message_read_receipts(message_id);
CREATE INDEX idx_read_receipts_user ON message_read_receipts(user_id);

-- =============================================
-- TYPING STATUS TABLE (Optional - usually handled by Redis)
-- =============================================
CREATE TABLE typing_statuses (
    id SERIAL PRIMARY KEY,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    started_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    
    CONSTRAINT unique_typing_status UNIQUE (conversation_id, user_id)
);

-- =============================================
-- DJANGO REQUIRED TABLES (Auto-created by Django)
-- =============================================
-- django_migrations
-- django_content_type
-- django_admin_log
-- django_session
-- auth_group
-- auth_group_permissions
-- auth_permission
-- users_groups (many-to-many)
-- users_user_permissions (many-to-many)
-- authtoken_token (for JWT)

-- =============================================
-- SAMPLE QUERIES
-- =============================================

-- Get all conversations for a user
-- SELECT c.* FROM conversations c
-- JOIN conversation_participants cp ON c.id = cp.conversation_id
-- WHERE cp.user_id = 1
-- ORDER BY c.updated_at DESC;

-- Get messages in a conversation
-- SELECT m.*, u.username as sender_name
-- FROM messages m
-- JOIN users u ON m.sender_id = u.id
-- WHERE m.conversation_id = 1
-- ORDER BY m.created_at ASC;

-- Get unread count for a user in a conversation
-- SELECT COUNT(*) FROM messages m
-- WHERE m.conversation_id = 1
-- AND m.sender_id != 1
-- AND NOT EXISTS (
--     SELECT 1 FROM message_read_receipts mrr
--     WHERE mrr.message_id = m.id AND mrr.user_id = 1
-- );

-- Get online users
-- SELECT * FROM users WHERE is_online = TRUE;