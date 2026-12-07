"""Route only the chaos relay's AMQP connection through Toxiproxy."""

from .postgres_settings import *  # noqa: F403

RABBITMQ_HOST = "toxiproxy-amqp"
