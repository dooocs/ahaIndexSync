UPDATE public.prompt_templates
SET model = 'deepseek-flash',
    model_base_url = 'https://api.deepseek.com',
    updated_at = now()
WHERE enabled IS TRUE
  AND (model, model_base_url) IS DISTINCT FROM
      ('deepseek-flash', 'https://api.deepseek.com');
