import json
import logging
import asyncio
from datetime import datetime

from channels.generic.websocket import AsyncWebsocketConsumer
from channels.db import database_sync_to_async
from django.contrib.auth import get_user_model
from django.utils import timezone

from .models import (
    Conversation,
    Message,
    MessageReadReceipt,
    ConversationParticipant
)
from .serializers import MessageSerializer

logger = logging.getLogger(__name__)

User = get_user_model()

# Throttle concurrent DB-bound message saves to avoid exhausting threadpool/DB connections.
# Tune this value to your environment (10 is conservative for dev).
MESSAGE_CONCURRENCY_LIMIT = 10
message_semaphore = asyncio.Semaphore(MESSAGE_CONCURRENCY_LIMIT)


class ChatConsumer(AsyncWebsocketConsumer):
    """
    WebSocket consumer for real-time chat functionality.
    - Adds concurrency control to prevent threadpool exhaustion.
    - Logs exceptions for easier debugging.
    """

    async def connect(self):
        try:
            self.user = self.scope.get('user')
            if not self.user or not self.user.is_authenticated:
                await self.close()
                return

            raw_id = self.scope['url_route']['kwargs'].get('conversation_id')
            try:
                # convert numeric strings to int for DB lookups
                self.conversation_id = int(raw_id) if raw_id is not None and str(raw_id).isdigit() else raw_id
            except Exception:
                logger.exception("Invalid conversation_id in scope")
                await self.close()
                return

            self.room_group_name = f'chat_{self.conversation_id}'

            is_participant = await self.is_conversation_participant()
            if not is_participant:
                logger.info("User %s not participant of conversation %s", self.user, self.conversation_id)
                await self.close()
                return

            # Join group
            if self.channel_layer is None:
                logger.error("channel_layer is None in connect(); check CHANNEL_LAYERS setting")
                await self.close()
                return

            await self.channel_layer.group_add(self.room_group_name, self.channel_name)

            # Update online status
            await self.set_user_online(True)

            # Notify others
            try:
                await self.channel_layer.group_send(
                    self.room_group_name,
                    {
                        'type': 'user_status',
                        'user_id': self.user.id,
                        'username': self.user.username,
                        'is_online': True
                    }
                )
            except Exception:
                logger.exception("Failed to send user_status on connect")

            await self.accept()
            logger.debug("WebSocket accepted for user %s conversation %s", self.user, self.conversation_id)

        except Exception:
            logger.exception("Error in connect()")
            # ensure socket closed on fatal connect error
            await self.close()

    async def disconnect(self, close_code):
        try:
            if hasattr(self, 'user') and self.user.is_authenticated:
                await self.set_user_online(False)
                # Notify others
                if hasattr(self, 'room_group_name') and self.channel_layer is not None:
                    try:
                        await self.channel_layer.group_send(
                            self.room_group_name,
                            {
                                'type': 'user_status',
                                'user_id': self.user.id,
                                'username': self.user.username,
                                'is_online': False
                            }
                        )
                    except Exception:
                        logger.exception("Failed to send user_status on disconnect")

                    try:
                        await self.channel_layer.group_discard(self.room_group_name, self.channel_name)
                    except Exception:
                        logger.exception("Failed to discard group in disconnect")
            logger.debug("WebSocket disconnected: %s (code=%s)", getattr(self, 'user', None), close_code)
        except Exception:
            logger.exception("Error in disconnect()")

    async def receive(self, text_data):
        try:
            data = json.loads(text_data)
            message_type = data.get('type', 'message')

            if message_type == 'message':
                await self.handle_chat_message(data)
            elif message_type == 'typing':
                await self.handle_typing(data)
            elif message_type == 'stop_typing':
                await self.handle_stop_typing(data)
            elif message_type == 'read':
                await self.handle_read_receipt(data)
            elif message_type == 'edit':
                await self.handle_edit_message(data)
            elif message_type == 'delete':
                await self.handle_delete_message(data)
            else:
                await self.send_error(f"Unknown message type: {message_type}")
        except json.JSONDecodeError:
            await self.send_error("Invalid JSON format")
        except Exception:
            logger.exception("Unhandled error in receive()")
            await self.send_error("Internal server error")

    async def handle_chat_message(self, data):
        content = data.get('content', '').strip()
        reply_to_id = data.get('reply_to')

        if not content:
            await self.send_error("Message content is required")
            return

        # Throttle concurrent DB-saves to avoid threadpool/DB exhaustion
        async with message_semaphore:
            message = await self.save_message(content, reply_to_id)

        if message:
            message_data = await self.serialize_message(message)
            try:
                await self.channel_layer.group_send(
                    self.room_group_name,
                    {
                        'type': 'chat_message',
                        'message': message_data
                    }
                )
            except Exception:
                logger.exception("Failed group_send chat_message")
            # Update conversation timestamp (fire-and-forget safe)
            try:
                await self.update_conversation_timestamp()
            except Exception:
                logger.exception("Failed to update conversation timestamp")

    async def handle_typing(self, data):
        try:
            await self.channel_layer.group_send(
                self.room_group_name,
                {
                    'type': 'typing_indicator',
                    'user_id': self.user.id,
                    'username': self.user.username,
                    'is_typing': True
                }
            )
        except Exception:
            logger.exception("Failed to send typing indicator")

    async def handle_stop_typing(self, data):
        try:
            await self.channel_layer.group_send(
                self.room_group_name,
                {
                    'type': 'typing_indicator',
                    'user_id': self.user.id,
                    'username': self.user.username,
                    'is_typing': False
                }
            )
        except Exception:
            logger.exception("Failed to send stop_typing indicator")

    async def handle_read_receipt(self, data):
        message_ids = data.get('message_ids', [])
        if not message_ids:
            return
        try:
            await self.mark_messages_read(message_ids)
            await self.channel_layer.group_send(
                self.room_group_name,
                {
                    'type': 'read_receipt',
                    'user_id': self.user.id,
                    'username': self.user.username,
                    'message_ids': message_ids,
                    'read_at': timezone.now().isoformat()
                }
            )
        except Exception:
            logger.exception("Failed handling read receipt")

    async def handle_edit_message(self, data):
        message_id = data.get('message_id')
        new_content = data.get('content', '').strip()
        if not message_id or not new_content:
            await self.send_error("Message ID and content are required")
            return
        try:
            success = await self.edit_message(message_id, new_content)
            if success:
                await self.channel_layer.group_send({
                    'type': 'message_edited',
                    'message_id': message_id,
                    'content': new_content,
                    'edited_by': self.user.id,
                    'edited_at': timezone.now().isoformat()
                })
        except Exception:
            logger.exception("Failed editing message")

    async def handle_delete_message(self, data):
        message_id = data.get('message_id')
        if not message_id:
            await self.send_error("Message ID is required")
            return
        try:
            success = await self.delete_message(message_id)
            if success:
                await self.channel_layer.group_send(
                    self.room_group_name,
                    {
                        'type': 'message_deleted',
                        'message_id': message_id,
                        'deleted_by': self.user.id
                    }
                )
        except Exception:
            logger.exception("Failed deleting message")

    # Group event handlers
    async def chat_message(self, event):
        await self.send(text_data=json.dumps({
            'type': 'message',
            'message': event['message']
        }))

    async def typing_indicator(self, event):
        if event['user_id'] != self.user.id:
            await self.send(text_data=json.dumps({
                'type': 'typing',
                'user_id': event['user_id'],
                'username': event['username'],
                'is_typing': event['is_typing']
            }))

    async def read_receipt(self, event):
        await self.send(text_data=json.dumps({
            'type': 'read',
            'user_id': event['user_id'],
            'username': event['username'],
            'message_ids': event['message_ids'],
            'read_at': event['read_at']
        }))

    async def user_status(self, event):
        if event['user_id'] != self.user.id:
            await self.send(text_data=json.dumps({
                'type': 'status',
                'user_id': event['user_id'],
                'username': event['username'],
                'is_online': event['is_online']
            }))

    async def message_edited(self, event):
        await self.send(text_data=json.dumps({
            'type': 'edited',
            'message_id': event['message_id'],
            'content': event['content'],
            'edited_by': event['edited_by'],
            'edited_at': event['edited_at']
        }))

    async def message_deleted(self, event):
        await self.send(text_data=json.dumps({
            'type': 'deleted',
            'message_id': event['message_id'],
            'deleted_by': event['deleted_by']
        }))

    async def send_error(self, error_message):
        logger.error("WebSocket error: %s (user=%s, conv=%s)", error_message, getattr(self, 'user', None), getattr(self, 'conversation_id', None))
        await self.send(text_data=json.dumps({'type': 'error', 'message': error_message}))

    # Database operations with logging
    @database_sync_to_async
    def is_conversation_participant(self):
        try:
            return ConversationParticipant.objects.filter(
                conversation_id=self.conversation_id,
                user=self.user
            ).exists()
        except Exception:
            logger.exception("is_conversation_participant DB error")
            return False

    @database_sync_to_async
    def save_message(self, content, reply_to_id=None):
        try:
            conversation = Conversation.objects.get(id=self.conversation_id)
            reply_to = None
            if reply_to_id:
                reply_to = Message.objects.filter(id=reply_to_id, conversation=conversation).first()

            message = Message.objects.create(
                conversation=conversation,
                sender=self.user,
                content=content,
                message_type='text',
                reply_to=reply_to
            )
            return message
        except Exception:
            logger.exception("Error saving message")
            return None

    @database_sync_to_async
    def serialize_message(self, message):
        try:
            serializer = MessageSerializer(message)
            data = serializer.data
            # Ensure datetimes are serialized (if your serializer doesn't)
            if 'created_at' in data and not isinstance(data['created_at'], str):
                data['created_at'] = message.created_at.isoformat()
            return data
        except Exception:
            logger.exception("serialize_message failed")
            return {}

    @database_sync_to_async
    def mark_messages_read(self, message_ids):
        try:
            messages = Message.objects.filter(
                id__in=message_ids,
                conversation_id=self.conversation_id
            ).exclude(sender=self.user)
            for message in messages:
                MessageReadReceipt.objects.get_or_create(
                    message=message,
                    user=self.user,
                    defaults={'read_at': timezone.now()}
                )
        except Exception:
            logger.exception("mark_messages_read DB error")

    @database_sync_to_async
    def edit_message(self, message_id, new_content):
        try:
            message = Message.objects.get(
                id=message_id,
                sender=self.user,
                conversation_id=self.conversation_id
            )
            message.content = new_content
            message.is_edited = True
            message.save()
            return True
        except Message.DoesNotExist:
            return False
        except Exception:
            logger.exception("edit_message DB error")
            return False

    @database_sync_to_async
    def delete_message(self, message_id):
        try:
            message = Message.objects.get(
                id=message_id,
                sender=self.user,
                conversation_id=self.conversation_id
            )
            message.is_deleted = True
            message.content = ""
            message.save()
            return True
        except Message.DoesNotExist:
            return False
        except Exception:
            logger.exception("delete_message DB error")
            return False

    @database_sync_to_async
    def set_user_online(self, is_online):
        try:
            # Store last_seen as timezone-aware ISO string for safety as well
            self.user.is_online = is_online
            self.user.last_seen = timezone.now()
            self.user.save(update_fields=['is_online', 'last_seen'])
        except Exception:
            logger.exception("set_user_online DB error")

    @database_sync_to_async
    def update_conversation_timestamp(self):
        try:
            Conversation.objects.filter(id=self.conversation_id).update(
                updated_at=timezone.now()
            )
        except Exception:
            logger.exception("update_conversation_timestamp DB error")


class NotificationConsumer(AsyncWebsocketConsumer):
    """
    Simple notification consumer with logging and group safety.
    """
    async def connect(self):
        try:
            self.user = self.scope.get('user')
            if not self.user or not self.user.is_authenticated:
                await self.close()
                return

            self.user_group_name = f'user_{self.user.id}'
            if self.channel_layer is None:
                logger.error("channel_layer is None in NotificationConsumer.connect")
                await self.close()
                return

            await self.channel_layer.group_add(self.user_group_name, self.channel_name)
            await self.accept()
        except Exception:
            logger.exception("NotificationConsumer connect failed")
            await self.close()

    async def disconnect(self, close_code):
        try:
            if hasattr(self, 'user_group_name') and self.channel_layer is not None:
                await self.channel_layer.group_discard(self.user_group_name, self.channel_name)
        except Exception:
            logger.exception("NotificationConsumer disconnect failed")

    async def new_message_notification(self, event):
        try:
            await self.send(text_data=json.dumps({
                'type': 'new_message',
                'conversation_id': event['conversation_id'],
                'message': event['message']
            }))
        except Exception:
            logger.exception("Failed to send new_message_notification")

    async def conversation_update(self, event):
        try:
            await self.send(text_data=json.dumps({
                'type': 'conversation_update',
                'conversation_id': event['conversation_id'],
                'data': event['data']
            }))
        except Exception:
            logger.exception("Failed to send conversation_update")
