# Queue and Event Broker Constants
NOTIFICATION_QUEUE_NAME = "notification_service:queue"
NOTIFICATION_DEAD_LETTER_QUEUE = "notification_service:dlq"

# Outbox Statuses
class OutboxStatus:
    PENDING = "pending"
    PROCESSING = "processing"
    PROCESSED = "processed"
    FAILED = "failed"

# Notification Delivery Statuses
class DeliveryStatus:
    QUEUED = "queued"
    SENT = "sent"
    DELIVERED = "delivered"
    FAILED = "failed"

# Provider Constants
class NotificationProvider:
    SMTP = "smtp"
    SES = "ses"
    SENDGRID = "sendgrid"

# Notification Type
class NotificationType:
    EMAIL = "email"
    SMS = "sms"
    PUSH = "push"
