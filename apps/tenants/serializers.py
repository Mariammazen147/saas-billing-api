from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from rest_framework import serializers

from .models import ApiKey, Membership, Role, Tenant

User = get_user_model()


class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True)

    class Meta:
        model = User
        fields = ["id", "username", "email", "password"]

    def validate_password(self, value):
        validate_password(value)
        return value

    def create(self, validated_data):
        return User.objects.create_user(**validated_data)


class TenantSerializer(serializers.ModelSerializer):
    role = serializers.CharField(read_only=True)

    class Meta:
        model = Tenant
        fields = ["id", "name", "slug", "role", "created_at"]
        read_only_fields = ["id", "created_at"]


class MembershipSerializer(serializers.ModelSerializer):
    username = serializers.SlugRelatedField(source="user", slug_field="username", queryset=User.objects.all())

    class Meta:
        model = Membership
        fields = ["id", "username", "role", "created_at"]
        read_only_fields = ["id", "created_at"]

    def validate_username(self, user):
        if self.instance is None and Membership.objects.filter(user=user).exists():
            raise serializers.ValidationError("This user is already a member of the tenant.")
        if self.instance is not None and user != self.instance.user:
            raise serializers.ValidationError("The user of a membership cannot be changed.")
        return user

    def validate_role(self, role):
        instance = self.instance
        if instance is not None and instance.role == Role.OWNER and role != Role.OWNER:
            if not Membership.objects.filter(role=Role.OWNER).exclude(pk=instance.pk).exists():
                raise serializers.ValidationError("A tenant must keep at least one owner.")
        return role


class ApiKeySerializer(serializers.ModelSerializer):
    class Meta:
        model = ApiKey
        fields = ["id", "name", "prefix", "created_at", "last_used_at", "revoked_at"]
        read_only_fields = ["id", "prefix", "created_at", "last_used_at", "revoked_at"]


class ApiKeyCreatedSerializer(ApiKeySerializer):
    key = serializers.CharField(read_only=True, help_text="The full key. Shown only once.")

    class Meta(ApiKeySerializer.Meta):
        fields = ApiKeySerializer.Meta.fields + ["key"]
