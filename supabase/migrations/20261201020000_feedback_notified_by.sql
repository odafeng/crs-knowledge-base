-- G15 #350: feedback is now mailed to the admins as it arrives, up to a daily number, and the rest in the 07:30 email.
-- notified_by records which path mailed each message, so the API can count today's instant mails.
alter table app.feedback
  add column notified_by text check (notified_by in ('instant', 'digest'));

-- Anything mailed before this column existed went out with the daily email.
update app.feedback set notified_by = 'digest' where notified_at is not null;

alter table app.feedback
  add constraint feedback_notified_check check ((notified_at is null) = (notified_by is null));
