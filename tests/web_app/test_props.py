import pytest
from aws_cdk import Duration

from gds_idea_cdk_constructs.web_app.props import (
    CronSchedule,
    RefreshSchedule,
    WebAppContainerProperties,
)


def test_refresh_schedule_accepts_rate():
    """Test that a rate-only RefreshSchedule is valid."""
    schedule = RefreshSchedule(rate=Duration.hours(1))
    assert schedule.rate is not None
    assert schedule.cron is None


def test_refresh_schedule_accepts_cron():
    """Test that a cron-only RefreshSchedule is valid."""
    schedule = RefreshSchedule(cron=CronSchedule(minute="0", hour="6"))
    assert schedule.cron.hour == "6"
    assert schedule.rate is None


def test_refresh_schedule_rejects_neither():
    """Test that RefreshSchedule requires at least one of rate or cron."""
    with pytest.raises(ValueError, match=r"exactly one of 'rate' or 'cron'"):
        RefreshSchedule()


def test_refresh_schedule_rejects_both():
    """Test that RefreshSchedule rejects setting both rate and cron."""
    with pytest.raises(ValueError, match=r"exactly one of 'rate' or 'cron'"):
        RefreshSchedule(rate=Duration.hours(1), cron=CronSchedule(minute="0", hour="6"))


def test_refresh_schedule_rejects_sub_minute_rate():
    """Test that a sub-minute rate is rejected at construction, not at synth."""
    with pytest.raises(ValueError, match=r"whole number of minutes"):
        RefreshSchedule(rate=Duration.seconds(30))


def test_refresh_schedule_rejects_fractional_minute_rate():
    """Test that a non-whole-minute rate is rejected."""
    with pytest.raises(ValueError, match=r"whole number of minutes"):
        RefreshSchedule(rate=Duration.seconds(90))


def test_refresh_schedule_every_constructor():
    """Test the every() convenience constructor."""
    schedule = RefreshSchedule.every(Duration.hours(6))
    assert schedule.rate is not None
    assert schedule.cron is None


def test_refresh_schedule_daily_at_constructor():
    """Test the daily_at() convenience constructor."""
    schedule = RefreshSchedule.daily_at(6)
    assert schedule.cron.hour == "6"
    assert schedule.cron.minute == "0"


def test_refresh_schedule_default_retry_settings():
    """Test the default retry policy values."""
    schedule = RefreshSchedule.every(Duration.hours(6))
    assert schedule.retry_attempts == 2
    assert schedule.max_event_age.to_minutes() == 60


def test_cron_schedule_requires_minute_and_hour():
    """Test that minute and hour are required (no silent partial expansion)."""
    with pytest.raises(TypeError):
        CronSchedule(hour="6")


def test_cron_schedule_defaults_to_europe_london():
    """Test that cron fields are interpreted in Europe/London by default."""
    cron = CronSchedule(minute="0", hour="6")
    assert cron.time_zone.timezone_name == "Europe/London"


def test_cron_schedule_rejects_both_day_and_week_day():
    """Test that day and week_day are mutually exclusive (AWS cron rule)."""
    with pytest.raises(ValueError, match=r"at most one of 'day' or 'week_day'"):
        CronSchedule(minute="0", hour="6", day="15", week_day="MON")


def test_container_props_rejects_no_room_for_replacement():
    """Test that a config with no room for a replacement task is rejected."""
    with pytest.raises(ValueError, match=r"no room for a replacement"):
        WebAppContainerProperties(
            desired_count=1, min_healthy_percent=100, max_healthy_percent=150
        )


def test_container_props_allows_zero_desired_count():
    """Test that a paused app (desired_count=0) is not rejected."""
    props = WebAppContainerProperties(desired_count=0)
    assert props.desired_count == 0


def test_container_props_defaults_are_valid():
    """Test that the default healthy percents leave room for a replacement."""
    props = WebAppContainerProperties()
    assert props.min_healthy_percent == 50
    assert props.max_healthy_percent == 200


@pytest.mark.parametrize("attempts", [-1, 186, 500])
def test_refresh_schedule_rejects_out_of_range_retry_attempts(attempts):
    """Test that retry_attempts outside the Scheduler range 0-185 is rejected."""
    with pytest.raises(ValueError, match=r"retry_attempts"):
        RefreshSchedule(rate=Duration.hours(1), retry_attempts=attempts)


@pytest.mark.parametrize("attempts", [0, 2, 185])
def test_refresh_schedule_accepts_boundary_retry_attempts(attempts):
    """Test that retry_attempts at the Scheduler limits is accepted."""
    schedule = RefreshSchedule(rate=Duration.hours(1), retry_attempts=attempts)
    assert schedule.retry_attempts == attempts


@pytest.mark.parametrize("max_event_age", [Duration.seconds(30), Duration.hours(25)])
def test_refresh_schedule_rejects_out_of_range_max_event_age(max_event_age):
    """Test that max_event_age outside 1 minute to 24 hours is rejected."""
    with pytest.raises(ValueError, match=r"max_event_age"):
        RefreshSchedule(rate=Duration.hours(1), max_event_age=max_event_age)


@pytest.mark.parametrize(
    ("minute", "hour"),
    [("0", "6"), ("*/15", "*"), ("0,30", "6,18"), ("0", "9-17"), ("5/15", "0")],
)
def test_cron_schedule_accepts_valid_minute_and_hour(minute, hour):
    """Test that well-formed minute and hour fields are accepted."""
    cron = CronSchedule(minute=minute, hour=hour)
    assert cron.minute == minute
    assert cron.hour == hour


@pytest.mark.parametrize(
    ("minute", "hour", "field_name"),
    [
        ("0", "banana", "hour"),
        ("0", "24", "hour"),
        ("60", "6", "minute"),
        ("", "6", "minute"),
        ("0", "5-", "hour"),
    ],
)
def test_cron_schedule_rejects_invalid_minute_and_hour(minute, hour, field_name):
    """Test that malformed or out-of-range fields fail at construction."""
    with pytest.raises(ValueError, match=rf"CronSchedule '{field_name}'"):
        CronSchedule(minute=minute, hour=hour)


def test_refresh_schedule_daily_at_rejects_invalid_hour():
    """Test that daily_at() surfaces an out-of-range hour at construction."""
    with pytest.raises(ValueError, match=r"CronSchedule 'hour'"):
        RefreshSchedule.daily_at(25)
