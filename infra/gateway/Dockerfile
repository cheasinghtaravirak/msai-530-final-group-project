# The gateway config is a template: at start the nginx image fills in ${SERVICE_HOST_SUFFIX} and
# ${NGINX_LOCAL_RESOLVERS} (the container's DNS servers). Empty suffix in Compose; ".railway.internal" on Railway.
FROM nginx:1.27-alpine
ENV SERVICE_HOST_SUFFIX="" NGINX_ENTRYPOINT_LOCAL_RESOLVERS=1
COPY default.conf.template /etc/nginx/templates/default.conf.template
