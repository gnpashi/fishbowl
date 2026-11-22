-- Limits on the number of model calls, enforced by the gateway like budgets: per agent
-- (agent_credentials.max_calls) and shared by a pool's members (budget_pools.max_calls).
-- NULL: no limit. A call counts once it is reserved (the provider is asked).
ALTER TABLE agent_credentials ADD COLUMN max_calls INTEGER CHECK (max_calls IS NULL OR max_calls > 0);
ALTER TABLE budget_pools ADD COLUMN max_calls INTEGER CHECK (max_calls IS NULL OR max_calls > 0);
