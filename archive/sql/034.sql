ALTER TABLE installation ADD COLUMN cleanup_extensions text[] NOT NULL DEFAULT ARRAY['jpg','jpeg','png','gif','webp','mp4','mp3','pdf','docx','xlsx','pptx','txt','zip'];
