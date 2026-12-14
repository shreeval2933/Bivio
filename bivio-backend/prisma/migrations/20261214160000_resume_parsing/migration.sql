-- AlterTable
ALTER TABLE "resumes" ADD COLUMN     "parse_error" TEXT,
ADD COLUMN     "parse_status" TEXT,
ADD COLUMN     "parsed_at" TIMESTAMP(3),
ADD COLUMN     "parsed_data" JSONB,
ADD COLUMN     "parser_version" TEXT;

