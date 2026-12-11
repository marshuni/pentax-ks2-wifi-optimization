URL="http://192.168.0.1/v1/photos/100_1206/IMGP6298.JPG"

echo "test,bytes,time_s,bytes_per_sec" > throughput.csv

for i in $(seq 1 10); do
    curl --noproxy '*' -f -sS \
        --max-time 120 \
        -o /dev/null \
        -w "$i,%{size_download},%{time_total},%{speed_download}\n" \
        "$URL" | tee -a throughput.csv
    sleep 2
done
