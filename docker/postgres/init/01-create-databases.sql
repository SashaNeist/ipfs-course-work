-- Отдельная база на каждый узел: узел 1 не должен видеть хранилище узла 2,
-- иначе репликация была бы «бесплатной» и ничего не проверяла.
-- Скрипт выполняется один раз, при первом создании volume pgdata.

CREATE DATABASE ipfs_node1;
CREATE DATABASE ipfs_node2;
CREATE DATABASE ipfs_node3;
