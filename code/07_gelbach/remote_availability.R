#!/usr/bin/env Rscript
# Step10: original all-country/year count-based availability, bounded resources.
suppressPackageStartupMessages({library(DBI);library(duckdb);library(jsonlite)})
cfg<-fromJSON(Sys.getenv('STEP10_CONFIG',unset='config/gelbach.json'))
report<-function(name,...) {
 x<-c(list(stage=name,updated_at=format(Sys.time(),tz='UTC',usetz=TRUE)),list(...));p<-file.path(cfg$logs,'stage.json')
 write_json(x,paste0(p,'.tmp'),auto_unbox=TRUE,pretty=TRUE);file.rename(paste0(p,'.tmp'),p);cat(toJSON(x,auto_unbox=TRUE),'\n');flush.console()
}
con<-dbConnect(duckdb::duckdb(),dbdir=':memory:')
dbExecute(con,'SET threads=6');dbExecute(con,"SET memory_limit='32GB'")
dbExecute(con,"SET max_temp_directory_size='200GB'")
dbExecute(con,paste0("SET temp_directory='",cfg$temp_dir,"'"))
report('availability_mapping_narrow_lookup')
# Same frozen supplier mapping version as Steps1-4. Project only the two required
# fields; identical ID/industry pairs are one lookup key, never a posting weight.
dbExecute(con,sprintf("CREATE TEMP TABLE company_mapping AS SELECT DISTINCT CAST(rcid AS BIGINT) rcid,CAST(naics_code AS VARCHAR) naics_code FROM read_parquet('%s',union_by_name=true) WHERE rcid IS NOT NULL",cfg$mapping_glob))
conflict<-dbGetQuery(con,'SELECT rcid,count(*) n FROM company_mapping GROUP BY rcid HAVING count(*)>1 LIMIT 20')
if(nrow(conflict))stop('Conflicting NAICS values for company ID: no arbitrary mapping or multiplied JOIN allowed')
report('availability_monthly_count_aggregation')
# Aggregate away employer labels, role and month before the dimension JOIN.
# Summing counts first is exactly the original availability estimand; no mean of
# cell shares, sample/T filters, geographical recoding, or threshold changes.
dbExecute(con,sprintf("CREATE TEMP TABLE annual_entity AS SELECT CAST(year AS INTEGER) AS year,CAST(country AS VARCHAR) country,CAST(metro_area AS VARCHAR) metro_area,CAST(rcid AS BIGINT) rcid,
 SUM(CAST(WFH_fully_remote AS DOUBLE)+CAST(WFH_territory_remote AS DOUBLE)+CAST(WFH_temporary_remote AS DOUBLE)+CAST(WFH_partial_office AS DOUBLE)) remote_posts,
 SUM(CAST(WFH_fully_office AS DOUBLE)+CAST(WFH_partial_office AS DOUBLE)+CAST(WFH_fully_remote AS DOUBLE)+CAST(WFH_territory_remote AS DOUBLE)+CAST(WFH_temporary_remote AS DOUBLE)) total_posts,
 count(*) monthly_cells FROM read_parquet('%s',union_by_name=true) GROUP BY ALL",cfg$postings))
before<-dbGetQuery(con,'SELECT count(*) n,sum(monthly_cells) monthly_cells,sum(remote_posts) remote_posts,sum(total_posts) total_posts FROM annual_entity')
dbExecute(con,"CREATE TEMP TABLE with_naics AS SELECT p.*,SUBSTRING(cm.naics_code,1,2) naics2 FROM annual_entity p LEFT JOIN company_mapping cm ON p.rcid=cm.rcid")
after<-dbGetQuery(con,'SELECT count(*) n,sum(monthly_cells) monthly_cells,sum(remote_posts) remote_posts,sum(total_posts) total_posts FROM with_naics')
stopifnot(identical(before,after))
report('availability_country_metro_naics2_year')
dbExecute(con,"CREATE TEMP TABLE available AS SELECT year,country,metro_area,naics2,SUM(remote_posts) remote_posts,SUM(total_posts) total_posts,CASE WHEN SUM(total_posts)>0 THEN SUM(remote_posts)*1.0/SUM(total_posts) ELSE NULL END avail_remote_share FROM with_naics WHERE naics2 IS NOT NULL GROUP BY year,country,metro_area,naics2")
stopifnot(nrow(dbGetQuery(con,'SELECT 1 FROM available GROUP BY year,country,metro_area,naics2 HAVING count(*)>1 LIMIT 1'))==0)
stopifnot(dbGetQuery(con,'SELECT count(*) n FROM available WHERE avail_remote_share<0 OR avail_remote_share>1')$n==0)
valid<-dbGetQuery(con,'SELECT sum(remote_posts) remote_posts,sum(total_posts) total_posts FROM with_naics WHERE naics2 IS NOT NULL')
produced<-dbGetQuery(con,'SELECT sum(remote_posts) remote_posts,sum(total_posts) total_posts FROM available')
stopifnot(identical(valid,produced))
dbExecute(con,sprintf("COPY available TO '%s' (FORMAT PARQUET,COMPRESSION ZSTD)",cfg$availability))
missing<-dbGetQuery(con,'SELECT SUM(CASE WHEN naics2 IS NULL THEN monthly_cells ELSE 0 END) monthly_cells_missing_industry,SUM(CASE WHEN naics2 IS NULL THEN total_posts ELSE 0 END) posts_missing_industry FROM with_naics')
ny<-dbGetQuery(con,"SELECT year,SUM(remote_posts) remote_posts,SUM(total_posts) total_posts,count(*) n_cells FROM available WHERE country='United States' AND year BETWEEN 2020 AND 2024 GROUP BY year ORDER BY year")
write.csv(ny,file.path(cfg$out,'availability_US_by_year.csv'),row.names=FALSE)
write_json(list(status='PASS',lookup='frozen full supplier rcid/naics_code narrow projection; identical pairs collapsed; conflicts fatal',lookup_keys=dbGetQuery(con,'SELECT count(*) n FROM company_mapping')$n,
 all_country_all_year_scope=TRUE,source_monthly=cfg$postings,mapping_source=cfg$mapping_glob,
 before_join=before,after_join=after,valid_industry_counts=valid,produced_counts=produced,missing_industry=missing,
 n_output_cells=dbGetQuery(con,'SELECT count(*) n FROM available')$n,key_unique=TRUE,share_range_valid=TRUE),
 file.path(cfg$out,'availability_validation.json'),pretty=TRUE,auto_unbox=TRUE,digits=16)
dbDisconnect(con,shutdown=TRUE);report('availability_complete')
