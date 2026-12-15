"""Unit tests for SlackBot._send_morning_summaries in src/bot/app.py

The daily morning summary lists a task only on the day before its deadline
and on the deadline day itself (IST calendar dates). The bot is built without
__init__, so nothing connects to Slack, Gemini or a database.
"""
import pytest
from datetime import datetime, timedelta
from unittest.mock import Mock, patch
import pytz
from src.bot.app import SlackBot
from src.services.notification_service import NotificationService
from src.utils.timezone import IST


def ist(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    """Build an IST datetime.

    Uses IST.localize: datetime(..., tzinfo=IST) would give pytz's LMT offset (+5:53).
    """
    return IST.localize(datetime(year, month, day, hour, minute))


# The daily summary job runs at 09:00 IST
RUN_TIME = ist(2026, 12, 15, 9, 0)


@pytest.fixture
def bot():
    """Create SlackBot with mocked dependencies."""
    bot = SlackBot.__new__(SlackBot)
    bot.reminder_repo = Mock()
    bot.notification_service = Mock()
    bot.ai_parser = None
    return bot


def run_summary(bot, run_time: datetime = RUN_TIME):
    """Run the morning summary as if the job fired at run_time."""
    with patch('src.utils.timezone.now_ist', return_value=run_time):
        bot._send_morning_summaries()


def summarised(bot) -> dict:
    """Map each user that got a summary to the reminder IDs it listed."""
    return {
        call.args[0]: [reminder.id for reminder in call.args[1]]
        for call in bot.notification_service.send_morning_summary.call_args_list
    }


class TestSummaryWindow:
    """Tests for which deadlines fall inside the summary window."""

    def test_excludes_deadline_after_tomorrow(self, bot, sample_reminder):
        """Test a task due in two weeks is not summarised."""
        bot.reminder_repo.get_pending.return_value = [
            sample_reminder(id=1, deadline_datetime=ist(2026, 12, 31, 17, 0))
        ]

        run_summary(bot)

        bot.notification_service.send_morning_summary.assert_not_called()

    def test_includes_deadline_tomorrow(self, bot, sample_reminder):
        """Test a task due tomorrow is summarised (the day before)."""
        bot.reminder_repo.get_pending.return_value = [
            sample_reminder(id=1, deadline_datetime=ist(2026, 12, 16, 17, 0))
        ]

        run_summary(bot)

        assert summarised(bot) == {'U123456': [1]}

    def test_includes_deadline_later_today(self, bot, sample_reminder):
        """Test a task due later today is summarised (the day itself)."""
        bot.reminder_repo.get_pending.return_value = [
            sample_reminder(id=1, deadline_datetime=ist(2026, 12, 15, 17, 0))
        ]

        run_summary(bot)

        assert summarised(bot) == {'U123456': [1]}

    def test_excludes_deadline_already_passed_today(self, bot, sample_reminder):
        """Test a task due earlier today, before the job ran, is not summarised."""
        bot.reminder_repo.get_pending.return_value = [
            sample_reminder(id=1, deadline_datetime=ist(2026, 12, 15, 8, 0))
        ]

        run_summary(bot)

        bot.notification_service.send_morning_summary.assert_not_called()

    def test_window_ends_at_end_of_tomorrow(self, bot, sample_reminder):
        """Test the window includes 23:59 tomorrow but not midnight after it."""
        bot.reminder_repo.get_pending.return_value = [
            sample_reminder(id=1, deadline_datetime=ist(2026, 12, 16, 23, 59)),
            sample_reminder(id=2, deadline_datetime=ist(2026, 12, 17, 0, 0))
        ]

        run_summary(bot)

        assert summarised(bot) == {'U123456': [1]}

    def test_naive_deadline_treated_as_ist(self, bot, sample_reminder):
        """Test a naive deadline is read as IST (16 Dec 20:00 IST, not UTC)."""
        bot.reminder_repo.get_pending.return_value = [
            sample_reminder(id=1, deadline_datetime=datetime(2026, 12, 16, 20, 0))
        ]

        run_summary(bot)

        assert summarised(bot) == {'U123456': [1]}

    def test_non_ist_deadline_uses_ist_date(self, bot, sample_reminder):
        """Test the window uses the IST date: 16 Dec 20:00 UTC is 17 Dec 01:30 IST."""
        bot.reminder_repo.get_pending.return_value = [
            sample_reminder(id=1, deadline_datetime=pytz.utc.localize(datetime(2026, 12, 16, 20, 0)))
        ]

        run_summary(bot)

        bot.notification_service.send_morning_summary.assert_not_called()

    def test_skips_reminder_without_deadline(self, bot, sample_reminder):
        """Test a reminder with no deadline is not summarised."""
        reminder = sample_reminder(id=1)
        reminder.deadline_datetime = None
        bot.reminder_repo.get_pending.return_value = [reminder]

        run_summary(bot)

        bot.notification_service.send_morning_summary.assert_not_called()


class TestSummaryRecipients:
    """Tests for grouping summaries by user."""

    def test_lists_only_tasks_in_window(self, bot, sample_reminder):
        """Test a user's summary leaves out tasks due after tomorrow."""
        today_task = sample_reminder(id=1, user_id='U1', deadline_datetime=ist(2026, 12, 15, 18, 0))
        tomorrow_task = sample_reminder(id=2, user_id='U1', deadline_datetime=ist(2026, 12, 16, 11, 0))
        later_task = sample_reminder(id=3, user_id='U1', deadline_datetime=ist(2026, 12, 31, 17, 0))
        bot.reminder_repo.get_pending.return_value = [today_task, tomorrow_task, later_task]

        run_summary(bot)

        bot.notification_service.send_morning_summary.assert_called_once_with(
            'U1',
            [today_task, tomorrow_task],
            ai_service=None,
            due_soon=True
        )

    def test_user_with_nothing_due_gets_no_summary(self, bot, sample_reminder):
        """Test only users with a task due today or tomorrow get a summary."""
        bot.reminder_repo.get_pending.return_value = [
            sample_reminder(id=1, user_id='U1', deadline_datetime=ist(2026, 12, 16, 17, 0)),
            sample_reminder(id=2, user_id='U2', deadline_datetime=ist(2026, 12, 31, 17, 0))
        ]

        run_summary(bot)

        assert summarised(bot) == {'U1': [1]}


class TestDailySchedule:
    """Tests for the summary across consecutive mornings."""

    def test_task_summarised_only_day_before_and_on_the_day(self, bot, sample_reminder):
        """Test an ETC set on 15 Dec for 31 Dec 5 PM is summarised on 30 and 31 Dec only."""
        bot.reminder_repo.get_pending.return_value = [
            sample_reminder(id=1, deadline_datetime=ist(2026, 12, 31, 17, 0))
        ]

        summary_days = []
        for offset in range(18):  # 15 Dec to 1 Jan, at 09:00 IST
            run_time = RUN_TIME + timedelta(days=offset)
            bot.notification_service.send_morning_summary.reset_mock()

            run_summary(bot, run_time)

            if bot.notification_service.send_morning_summary.called:
                summary_days.append(run_time.date())

        assert summary_days == [datetime(2026, 12, 30).date(), datetime(2026, 12, 31).date()]


class TestSummaryHeading:
    """Tests for the heading of the summary DM."""

    @pytest.fixture
    def service(self):
        """Create NotificationService with a mocked Slack client and no Slack lookups."""
        client = Mock()
        client.chat_postMessage.return_value = {'ok': True}
        service = NotificationService(client)
        service.fetch_parent_message = Mock(return_value=None)
        service.get_message_permalink = Mock(return_value='https://slack.test/thread')
        return service

    def test_daily_summary_says_due_today_or_tomorrow(self, service, sample_reminder):
        """Test the daily summary heading counts only tasks due today or tomorrow."""
        service.send_morning_summary('U1', [sample_reminder(id=1)], due_soon=True)

        text = service.client.chat_postMessage.call_args.kwargs['text']
        assert 'You have 1 task due today or tomorrow:' in text
        assert 'pending' not in text

    def test_on_demand_summary_keeps_pending_wording(self, service, sample_reminder):
        """Test /etc-summary (no due_soon) keeps the "pending tasks" heading."""
        service.send_morning_summary('U1', [sample_reminder(id=1), sample_reminder(id=2)])

        text = service.client.chat_postMessage.call_args.kwargs['text']
        assert 'You have 2 pending tasks:' in text
