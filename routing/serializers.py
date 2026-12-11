from rest_framework import serializers


class RoutePlanRequestSerializer(serializers.Serializer):
    start = serializers.CharField(max_length=255, trim_whitespace=True)
    finish = serializers.CharField(max_length=255, trim_whitespace=True)
    start_full_tank = serializers.BooleanField(default=True, required=False)

    def validate_start(self, value: str) -> str:
        if not value:
            raise serializers.ValidationError("Start location is required.")
        return value

    def validate_finish(self, value: str) -> str:
        if not value:
            raise serializers.ValidationError("Finish location is required.")
        return value
