FROM 235494822917.dkr.ecr.us-east-1.amazonaws.com/system-tests/third-party/docker.io/apache/spark:3.4.4@sha256:1a506cfa2b24428d635194dacc97fb043092b61fa9f4543ffc2a67f864c308cf

WORKDIR /opt/spark/work-dir

USER root
COPY launch.sh /opt/spark/work-dir/launch.sh
RUN chown spark:spark /opt/spark/work-dir/launch.sh
RUN chmod +x /opt/spark/work-dir/launch.sh
USER spark

CMD ["/opt/spark/work-dir/launch.sh"]
