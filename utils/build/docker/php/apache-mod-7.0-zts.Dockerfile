FROM system_tests_base_php_apache_mod_7_0_zts

ENV PHP_VERSION=7.0
ENV VARIANT=release-zts

ADD utils/build/docker/php/apache-mod/php.conf /etc/apache2/mods-available/php.conf
RUN ln -sf /etc/apache2/mods-available/php.conf /etc/apache2/mods-enabled/php.conf
ADD utils/build/docker/php/apache-mod/entrypoint.sh /entrypoint.sh
ADD utils/build/docker/php/weblogs/plain /var/www/html
ADD utils/build/docker/php/common/rewrite-rules.conf /var/www/html/rewrite-rules.conf
ADD utils/build/docker/php/common/ffe.php /var/www/html/ffe.php
ADD utils/build/docker/php/common/php.ini /etc/php/php.ini
ADD utils/build/docker/php/common/install_ddtrace.sh /install_ddtrace.sh

ADD binaries* /binaries/
RUN /install_ddtrace.sh 1

RUN echo "#!/bin/bash\nexec dumb-init /entrypoint.sh" > /binaries/app.sh
