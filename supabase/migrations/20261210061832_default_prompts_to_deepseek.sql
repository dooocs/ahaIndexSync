ALTER TABLE public.prompt_templates
    ALTER COLUMN model SET DEFAULT 'deepseek-flash',
    ALTER COLUMN model_base_url SET DEFAULT 'https://api.deepseek.com';

UPDATE public.prompt_templates
SET model = 'deepseek-flash', model_base_url = 'https://api.deepseek.com'
WHERE (model, model_base_url) IS DISTINCT FROM ('deepseek-flash', 'https://api.deepseek.com');
