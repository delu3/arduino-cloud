-- 緊急時に新規レコードへの自動割当だけを停止する。既存の関連付けを保存する。
begin;
alter table public.measurements disable trigger measurement_session;
commit;