CREATE DATABASE datlaeuft_mcp;

CREATE USER 'datlaeuft_mcp_view'@'localhost' IDENTIFIED VIA unix_socket ACCOUNT LOCK;
CREATE USER 'datlaeuft_mcp'@'localhost' IDENTIFIED VIA unix_socket
    WITH MAX_USER_CONNECTIONS 2 MAX_STATEMENT_TIME 5;

GRANT SELECT (local_status, deleted_at, recording_date, is_high_priority,
              erp_sync_state, document_sync_error, media_sync_error)
    ON datlaeuft.commission TO 'datlaeuft_mcp_view'@'localhost';
GRANT SELECT (state, created_at)
    ON datlaeuft.erp_outbox_operation TO 'datlaeuft_mcp_view'@'localhost';

CREATE DEFINER = 'datlaeuft_mcp_view'@'localhost' SQL SECURITY DEFINER
VIEW datlaeuft_mcp.commission_overview AS
SELECT
    COUNT(*) AS total,
    COUNT(CASE WHEN local_status = 'recorded' THEN 1 END) AS recorded_count,
    COUNT(CASE WHEN local_status = 'waiting_for_approval' THEN 1 END) AS awaiting_approval,
    COUNT(CASE WHEN local_status = 'waiting_for_acceptance' THEN 1 END) AS awaiting_acceptance,
    COUNT(CASE WHEN local_status = 'open' THEN 1 END) AS open_count,
    COUNT(CASE WHEN local_status = 'in_progress' THEN 1 END) AS in_progress,
    COUNT(CASE WHEN local_status = 'completion_review' THEN 1 END) AS completion_review,
    COUNT(CASE WHEN local_status = 'tenant_charge_review' THEN 1 END) AS tenant_charge_review,
    COUNT(CASE WHEN local_status = 'done' THEN 1 END) AS done_count,
    COUNT(CASE WHEN local_status = 'awaiting_invoice' THEN 1 END) AS awaiting_invoice,
    COUNT(CASE WHEN local_status = 'canceled' THEN 1 END) AS canceled_count,
    COUNT(CASE WHEN local_status = 'open' AND is_high_priority = 1 THEN 1 END) AS urgent_open,
    COUNT(CASE WHEN local_status = 'open' AND recording_date < UTC_TIMESTAMP() - INTERVAL 30 DAY THEN 1 END) AS older_open,
    COUNT(CASE WHEN local_status = 'open' AND recording_date IS NULL THEN 1 END) AS undated_open
FROM datlaeuft.commission
WHERE deleted_at IS NULL AND local_status <> 'deleted';

CREATE DEFINER = 'datlaeuft_mcp_view'@'localhost' SQL SECURITY DEFINER
VIEW datlaeuft_mcp.sync_overview AS
SELECT
    COUNT(CASE WHEN erp_sync_state = 'pending' THEN 1 END) AS erp_pending,
    COUNT(CASE WHEN erp_sync_state = 'synced' THEN 1 END) AS erp_synced,
    COUNT(CASE WHEN erp_sync_state = 'failed' THEN 1 END) AS erp_failed,
    COUNT(document_sync_error) AS document_errors,
    COUNT(media_sync_error) AS media_errors,
    COUNT(CASE WHEN erp_sync_state = 'failed' OR document_sync_error IS NOT NULL
               OR media_sync_error IS NOT NULL THEN 1 END) AS affected
FROM datlaeuft.commission
WHERE deleted_at IS NULL AND local_status <> 'deleted';

CREATE DEFINER = 'datlaeuft_mcp_view'@'localhost' SQL SECURITY DEFINER
VIEW datlaeuft_mcp.erp_queue AS
SELECT
    COUNT(CASE WHEN state = 'pending' THEN 1 END) AS pending_count,
    COUNT(CASE WHEN state = 'processing' THEN 1 END) AS processing_count,
    COUNT(CASE WHEN state = 'failed' THEN 1 END) AS failed_count,
    COUNT(CASE WHEN created_at < UTC_TIMESTAMP() - INTERVAL 1 DAY THEN 1 END) AS older_count
FROM datlaeuft.erp_outbox_operation
WHERE state IN ('pending', 'processing', 'failed');

GRANT SELECT ON datlaeuft_mcp.commission_overview TO 'datlaeuft_mcp'@'localhost';
GRANT SELECT ON datlaeuft_mcp.sync_overview TO 'datlaeuft_mcp'@'localhost';
GRANT SELECT ON datlaeuft_mcp.erp_queue TO 'datlaeuft_mcp'@'localhost';
