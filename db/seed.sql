-- =============================================================================
-- Sample Seed Data (Idempotent — Safe to Re-Run)
-- =============================================================================
-- Deterministic UUIDs spread across all three pre-split UUID ranges:
--   Range 1: 0000... - 5555...
--   Range 2: 5555... - aaaa...
--   Range 3: aaaa... - ffff...
-- =============================================================================

INSERT INTO customers (customer_id, full_name, email, phone, kyc_status)
VALUES
    ('11111111-1111-4111-8111-111111111101', 'Ahmed Gaafar',   'ahmed.gaafar@alexu.edu.eg',   '+201001112201', 'VERIFIED'),
    ('22222222-2222-4222-8222-222222222202', 'Nour El-Din',    'nour.eldin@alexu.edu.eg',     '+201001112202', 'VERIFIED'),
    ('66666666-6666-4666-8666-666666666603', 'Salma Hassan',   'salma.hassan@alexu.edu.eg',   '+201001112203', 'VERIFIED'),
    ('77777777-7777-4777-8777-777777777704', 'Omar Khaled',    'omar.khaled@alexu.edu.eg',    '+201001112204', 'VERIFIED'),
    ('bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbb05', 'Mariam Tarek',   'mariam.tarek@alexu.edu.eg',   '+201001112205', 'VERIFIED'),
    ('cccccccc-cccc-4ccc-8ccc-cccccccccc06', 'Youssef Mostafa','youssef.mostafa@alexu.edu.eg','+201001112206', 'VERIFIED')
ON CONFLICT (customer_id) DO NOTHING;

INSERT INTO accounts (account_id, customer_id, account_number, account_type, currency, balance, status)
VALUES
    ('10000000-0000-4000-8000-000000000001', '11111111-1111-4111-8111-111111111101', 'EG-ALEX-100001', 'CHECKING', 'EGP', 50000.00, 'ACTIVE'),
    ('30000000-0000-4000-8000-000000000002', '22222222-2222-4222-8222-222222222202', 'EG-ALEX-100002', 'CHECKING', 'EGP', 50000.00, 'ACTIVE'),
    ('60000000-0000-4000-8000-000000000003', '66666666-6666-4666-8666-666666666603', 'EG-ALEX-100003', 'CHECKING', 'EGP', 50000.00, 'ACTIVE'),
    ('80000000-0000-4000-8000-000000000004', '77777777-7777-4777-8777-777777777704', 'EG-ALEX-100004', 'SAVINGS',  'EGP', 50000.00, 'ACTIVE'),
    ('b0000000-0000-4000-8000-000000000005', 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbb05', 'EG-ALEX-100005', 'CHECKING', 'EGP', 50000.00, 'ACTIVE'),
    ('e0000000-0000-4000-8000-000000000006', 'cccccccc-cccc-4ccc-8ccc-cccccccccc06', 'EG-ALEX-100006', 'SAVINGS',  'EGP', 50000.00, 'ACTIVE')
ON CONFLICT (account_id) DO NOTHING;

-- Opening deposit ledger entries so total ledger balance == total account balance (300,000.00 EGP)
INSERT INTO ledger_entries (entry_id, transfer_id, account_id, entry_type, amount, balance_after)
VALUES
    ('19999999-0000-4000-8000-000000000001', NULL, '10000000-0000-4000-8000-000000000001', 'OPENING_DEPOSIT', 50000.00, 50000.00),
    ('39999999-0000-4000-8000-000000000002', NULL, '30000000-0000-4000-8000-000000000002', 'OPENING_DEPOSIT', 50000.00, 50000.00),
    ('69999999-0000-4000-8000-000000000003', NULL, '60000000-0000-4000-8000-000000000003', 'OPENING_DEPOSIT', 50000.00, 50000.00),
    ('89999999-0000-4000-8000-000000000004', NULL, '80000000-0000-4000-8000-000000000004', 'OPENING_DEPOSIT', 50000.00, 50000.00),
    ('b9999999-0000-4000-8000-000000000005', NULL, 'b0000000-0000-4000-8000-000000000005', 'OPENING_DEPOSIT', 50000.00, 50000.00),
    ('e9999999-0000-4000-8000-000000000006', NULL, 'e0000000-0000-4000-8000-000000000006', 'OPENING_DEPOSIT', 50000.00, 50000.00)
ON CONFLICT (entry_id) DO NOTHING;
